# -*- coding: utf-8 -*-

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class HrRequestType(models.Model):
    """Los pedidos a RRHH que no son una licencia ni horas extra.

    Un adelanto de sueldo, una constancia de trabajo, un cambio de datos.
    Van todos por el mismo circuito —se piden, RRHH aprueba o rechaza— y lo
    único que cambia es qué hay que preguntar. Por eso el tipo es
    configurable: sumar «Certificado de haberes» no debería requerir tocar
    código.

    Licencias y horas extra no entran acá a propósito: cada una tiene
    consecuencias propias (una justifica ausencias, la otra suma horas) y
    vive en su modelo.
    """

    _name = 'hr.request.type'
    _description = 'Tipo de solicitud a RRHH'
    _order = 'sequence, name'

    name = fields.Char(
        string='Nombre',
        required=True,
        translate=True
    )

    sequence = fields.Integer(
        string='Secuencia',
        default=10
    )

    active = fields.Boolean(
        string='Activo',
        default=True
    )

    description = fields.Text(
        string='Aclaración para el empleado',
        help='Se muestra debajo del tipo en el portal: qué incluye, qué '
             'documentación hace falta, cuánto suele demorar.'
    )

    available_in_portal = fields.Boolean(
        string='Se puede pedir desde el portal',
        default=True,
        help='Desmarcalo para los tipos que solo carga RRHH.'
    )

    requires_amount = fields.Boolean(
        string='Pide un importe',
        help='Para lo que se pide en pesos, como un adelanto de sueldo.'
    )

    requires_document = fields.Boolean(
        string='Pide un adjunto',
        help='El portal exige subir el comprobante antes de enviar.'
    )

    _sql_constraints = [
        ('name_unique', 'unique(name)', 'Ya existe un tipo con ese nombre.'),
    ]


class HrRequest(models.Model):
    _name = 'hr.request'
    _description = 'Solicitud a RRHH'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'request_date desc, id desc'

    # El empleado puede no estar vinculado: el portal admite escribir el
    # nombre a mano, igual que en licencias, y RRHH lo vincula después.
    employee_id = fields.Many2one(
        'hr.employee',
        string='Empleado',
        tracking=True,
        index=True
    )

    employee_name = fields.Char(
        string='Nombre del empleado',
        tracking=True
    )

    work_area_id = fields.Many2one(
        'hr.work.area',
        string='Área de trabajo',
        ondelete='set null',
        tracking=True
    )

    request_type_id = fields.Many2one(
        'hr.request.type',
        string='Tipo de solicitud',
        required=True,
        ondelete='restrict',
        tracking=True
    )

    requires_amount = fields.Boolean(
        related='request_type_id.requires_amount'
    )

    request_date = fields.Datetime(
        string='Fecha de la solicitud',
        default=fields.Datetime.now,
        tracking=True
    )

    amount = fields.Monetary(
        string='Importe solicitado',
        currency_field='currency_id',
        tracking=True
    )

    currency_id = fields.Many2one(
        'res.currency',
        string='Moneda',
        default=lambda self: self.env.company.currency_id
    )

    description = fields.Text(
        string='Detalle',
        required=True,
        tracking=True
    )

    document = fields.Binary(
        string='Adjunto',
        attachment=True,
        copy=False
    )

    document_name = fields.Char(
        string='Nombre del adjunto',
        copy=False
    )

    state = fields.Selection([
        ('draft', 'Borrador'),
        ('pending', 'Pendiente de Aprobación'),
        ('approved', 'Aprobada'),
        ('rejected', 'Rechazada'),
    ], string='Estado', default='draft', required=True, tracking=True)

    approver_id = fields.Many2one(
        'res.users',
        string='Aprobador',
        readonly=True
    )

    approver_date = fields.Datetime(
        string='Fecha de aprobación',
        readonly=True
    )

    reject_id = fields.Many2one(
        'res.users',
        string='Rechazador',
        readonly=True
    )

    reject_date = fields.Datetime(
        string='Fecha de rechazo',
        readonly=True
    )

    resolution = fields.Text(
        string='Respuesta de RRHH',
        tracking=True,
        help='Qué se resolvió. Le llega al empleado con el aviso.'
    )

    active = fields.Boolean(
        string='Activo',
        default=True
    )

    @api.constrains('employee_id', 'employee_name')
    def _check_employee(self):
        for record in self:
            if not record.employee_id and not (record.employee_name or '').strip():
                raise ValidationError(_(
                    'Indicá el empleado o al menos su nombre.'
                ))

    @api.constrains('amount', 'request_type_id')
    def _check_amount(self):
        for record in self:
            if record.request_type_id.requires_amount and record.amount <= 0:
                raise ValidationError(_(
                    '«%s» necesita un importe mayor que cero.'
                ) % record.request_type_id.name)

    @api.onchange('employee_id')
    def _onchange_employee_id(self):
        if self.employee_id:
            self.employee_name = self.employee_id.name

            if self.employee_id.work_area_id:
                self.work_area_id = self.employee_id.work_area_id

    def name_get(self):
        result = []

        for record in self:
            quien = record.employee_id.name or record.employee_name or ''
            tipo = record.request_type_id.name or _('Solicitud')

            result.append((
                record.id,
                '%s · %s' % (tipo, quien) if quien else tipo,
            ))

        return result

    # ------------------------------------------------------------------
    # Avisos
    # ------------------------------------------------------------------
    def _notification_partners(self):
        """A quién le llega la solicitud.

        Se reusa la configuración de licencias: los grupos de notificación
        cargados en los establecimientos. Si RRHH ya definió quién recibe
        las licencias, no tiene sentido pedirle que lo defina otra vez.
        """
        self.ensure_one()

        groups = self.env['hr.work.site'].sudo().search([
            ('notification_group_id', '!=', False),
        ]).mapped('notification_group_id')

        return groups.mapped('users').mapped('partner_id')

    def _notify_employee(self, subject, body_html):
        self.ensure_one()

        user = self.employee_id.user_id

        if user and user.partner_id:
            self.message_post(
                subject=subject,
                body=body_html,
                partner_ids=[user.partner_id.id],
                subtype_xmlid='mail.mt_comment',
            )

    # ------------------------------------------------------------------
    # Circuito
    # ------------------------------------------------------------------
    def action_confirm(self):
        for record in self:
            if record.state != 'draft':
                raise UserError(_(
                    'Solo se puede enviar una solicitud en borrador.'
                ))

            record.state = 'pending'

            partners = record._notification_partners()

            if not partners:
                continue

            record.message_post(
                subject=_('Nueva solicitud: %s') % record.request_type_id.name,
                body=_(
                    '<p><b>%(quien)s</b> hizo una solicitud de '
                    '<b>%(tipo)s</b>.</p>'
                    '<ul>'
                    '<li><b>Área:</b> %(area)s</li>'
                    '<li><b>Importe:</b> %(importe)s</li>'
                    '<li><b>Detalle:</b> %(detalle)s</li>'
                    '<li><b>Adjunto:</b> %(adjunto)s</li>'
                    '</ul>'
                ) % {
                    'quien': record.employee_id.name or record.employee_name or '',
                    'tipo': record.request_type_id.name or '',
                    'area': record.work_area_id.name or _('Sin especificar'),
                    'importe': record.amount or _('No aplica'),
                    'detalle': (record.description or '').replace('\n', '<br/>'),
                    'adjunto': record.document_name or _('Sin adjunto'),
                },
                partner_ids=partners.ids,
                subtype_xmlid='mail.mt_comment',
            )

    def action_approve(self):
        for record in self:
            if record.state != 'pending':
                raise UserError(_(
                    'Solo se puede aprobar una solicitud pendiente.'
                ))

            record.write({
                'state': 'approved',
                'approver_id': self.env.user.id,
                'approver_date': fields.Datetime.now(),
            })

            record._notify_employee(
                _('Solicitud aprobada'),
                _(
                    '<p>Tu solicitud de <b>%(tipo)s</b> fue '
                    '<b>aprobada</b>.</p><p>%(respuesta)s</p>'
                ) % {
                    'tipo': record.request_type_id.name or '',
                    'respuesta': (record.resolution or '').replace('\n', '<br/>'),
                },
            )

    def action_reject(self):
        for record in self:
            if record.state != 'pending':
                raise UserError(_(
                    'Solo se puede rechazar una solicitud pendiente.'
                ))

            record.write({
                'state': 'rejected',
                'reject_id': self.env.user.id,
                'reject_date': fields.Datetime.now(),
            })

            record._notify_employee(
                _('Solicitud rechazada'),
                _(
                    '<p>Tu solicitud de <b>%(tipo)s</b> fue '
                    '<b>rechazada</b>.</p><p>%(respuesta)s</p>'
                ) % {
                    'tipo': record.request_type_id.name or '',
                    'respuesta': (
                        record.resolution
                        or _('Consultá con RRHH por los motivos.')
                    ).replace('\n', '<br/>'),
                },
            )

    def action_reset_draft(self):
        for record in self:
            if record.state not in ('rejected', 'pending'):
                raise UserError(_(
                    'Solo se pueden volver a borrador las solicitudes '
                    'pendientes o rechazadas.'
                ))

        self.write({
            'state': 'draft',
            'approver_id': False,
            'approver_date': False,
            'reject_id': False,
            'reject_date': False,
        })
