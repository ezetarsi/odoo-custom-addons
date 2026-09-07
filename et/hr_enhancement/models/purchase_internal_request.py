# -*- coding: utf-8 -*-

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class PurchaseInternalRequest(models.Model):
    """Lo que un empleado necesita que la empresa le compre.

    Nace en el portal interno —el empleado escribe el asunto, pega el link
    de donde lo vio y sube fotos de lo que necesita— y aterriza en Compras,
    que decide si se compra. No es una orden de compra ni pretende serlo:
    es el pedido previo, el que hoy llega por WhatsApp y se pierde.

    El modelo no se llama `purchase.request` a propósito: ese nombre lo usa
    el módulo homónimo de la OCA y el repositorio ya trae otros módulos de
    purchase-workflow. Si algún día se instala, no se pisan.
    """

    _name = 'purchase.internal.request'
    _description = 'Solicitud de compra'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'request_date desc, id desc'

    name = fields.Char(
        string='Asunto',
        required=True,
        tracking=True,
        help='En una línea, qué se necesita comprar.'
    )

    # A diferencia de las solicitudes de RRHH, acá el empleado no puede
    # quedar suelto como texto: Compras necesita saber a quién entregarle
    # lo que compra y a qué área imputarlo.
    employee_id = fields.Many2one(
        'hr.employee',
        string='Empleado',
        required=True,
        ondelete='restrict',
        tracking=True,
        index=True
    )

    # No se pregunta en el portal: sale de la ficha del empleado. Es
    # información gratis para Compras y un campo menos que completar.
    work_area_id = fields.Many2one(
        'hr.work.area',
        string='Área de trabajo',
        ondelete='set null',
        tracking=True
    )

    request_date = fields.Datetime(
        string='Fecha de la solicitud',
        default=fields.Datetime.now,
        tracking=True
    )

    description = fields.Text(
        string='Descripción',
        required=True,
        tracking=True,
        help='Qué necesita, para qué, y el link de dónde lo vio '
             '(Mercado Libre u otra tienda).'
    )

    # Las fotos son adjuntos y no un campo binario porque suelen ser
    # varias —la caja, la etiqueta, el repuesto roto— y con un solo
    # binario habría que elegir cuál se guarda.
    photo_ids = fields.Many2many(
        'ir.attachment',
        'purchase_internal_request_photo_rel',
        'request_id',
        'attachment_id',
        string='Fotos',
        help='Imágenes de lo que se necesita o del problema que motiva la '
             'compra.'
    )

    photo_count = fields.Integer(
        string='Cantidad de fotos',
        compute='_compute_photo_count'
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
        string='Respuesta de Compras',
        tracking=True,
        help='Qué se resolvió. Le llega al empleado con el aviso.'
    )

    active = fields.Boolean(
        string='Activo',
        default=True
    )

    @api.depends('photo_ids')
    def _compute_photo_count(self):
        for record in self:
            record.photo_count = len(record.photo_ids)

    @api.constrains('description')
    def _check_description(self):
        for record in self:
            if not (record.description or '').strip():
                raise ValidationError(_(
                    'Contá en la descripción qué necesitás comprar.'
                ))

    @api.onchange('employee_id')
    def _onchange_employee_id(self):
        if self.employee_id and self.employee_id.work_area_id:
            self.work_area_id = self.employee_id.work_area_id

    # ------------------------------------------------------------------
    # Avisos
    # ------------------------------------------------------------------
    def _notification_partners(self):
        """A quién le llega la solicitud.

        A los responsables de Compras, que son los que deciden. Sale del
        grupo del módulo y no de una configuración propia: quien administra
        Compras ya está marcado ahí y no tiene sentido pedirle a nadie que
        lo vuelva a declarar en otra pantalla.
        """
        self.ensure_one()

        group = self.env.ref(
            'purchase.group_purchase_manager', raise_if_not_found=False
        )

        if not group:
            return self.env['res.partner'].browse()

        return group.sudo().users.mapped('partner_id')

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
                subject=_('Nueva solicitud de compra: %s') % record.name,
                body=_(
                    '<p><b>%(quien)s</b> pidió una compra.</p>'
                    '<ul>'
                    '<li><b>Asunto:</b> %(asunto)s</li>'
                    '<li><b>Área:</b> %(area)s</li>'
                    '<li><b>Descripción:</b> %(detalle)s</li>'
                    '<li><b>Fotos:</b> %(fotos)s</li>'
                    '</ul>'
                ) % {
                    'quien': record.employee_id.name or '',
                    'asunto': record.name or '',
                    'area': record.work_area_id.name or _('Sin especificar'),
                    'detalle': (record.description or '').replace('\n', '<br/>'),
                    'fotos': record.photo_count or _('Sin fotos'),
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
                _('Solicitud de compra aprobada'),
                _(
                    '<p>Tu solicitud de compra <b>%(asunto)s</b> fue '
                    '<b>aprobada</b>.</p><p>%(respuesta)s</p>'
                ) % {
                    'asunto': record.name or '',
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
                _('Solicitud de compra rechazada'),
                _(
                    '<p>Tu solicitud de compra <b>%(asunto)s</b> fue '
                    '<b>rechazada</b>.</p><p>%(respuesta)s</p>'
                ) % {
                    'asunto': record.name or '',
                    'respuesta': (
                        record.resolution
                        or _('Consultá con Compras por los motivos.')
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
