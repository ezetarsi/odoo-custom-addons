# -*- coding: utf-8 -*-
"""Legajo y sanciones del empleado.

Un solo modelo con `type` y no dos modelos: las dos cosas tienen la misma
forma -asunto, fecha, descripción y N archivos- y separarlas duplicaría la
vista, los permisos y el manejo de adjuntos. Lo que cambia entre una y otra
son campos propios, que se muestran con `attrs` según el tipo; es el mismo
patrón que usa Odoo en `account.move` con `move_type`.

Todo el modelo es visible solo para el Administrador de RRHH. No hay
`ir.rule` por tipo porque no hace falta: nadie más tiene acceso de lectura.
Si algún día el legajo se abre a los supervisores, hay que agregar la regla
que deje las sanciones afuera ANTES de ampliar el ACL.
"""

from odoo import api, fields, models
from odoo.exceptions import ValidationError


class HrEmployeeDocument(models.Model):
    _name = 'hr.employee.document'
    _description = 'Legajo y sanciones del empleado'
    _inherit = ['mail.thread']
    _order = 'date desc, id desc'

    employee_id = fields.Many2one(
        'hr.employee',
        string='Empleado',
        required=True,
        ondelete='cascade',
        index=True,
        tracking=True,
    )
    name = fields.Char(string='Asunto', required=True, tracking=True)
    type = fields.Selection(
        [('legajo', 'Legajo'), ('disciplina', 'Conducta disciplinaria')],
        string='Tipo',
        required=True,
        default='legajo',
        tracking=True,
    )
    date = fields.Date(
        string='Fecha',
        required=True,
        default=fields.Date.context_today,
        tracking=True,
        help='Fecha del documento o del hecho. La de carga queda registrada '
             'aparte, en "Cargado el".',
    )
    description = fields.Text(string='Descripción')

    attachment_ids = fields.Many2many(
        'ir.attachment',
        'hr_employee_document_attachment_rel',
        'document_id',
        'attachment_id',
        string='Archivos',
        help='Se pueden seleccionar varios archivos a la vez.',
    )
    attachment_count = fields.Integer(
        string='Archivos', compute='_compute_attachment_count')

    # Se guardan aparte de create_date/create_uid para poder mostrarlos en la
    # lista: los campos automáticos no se pueden poner en un árbol editable.
    upload_date = fields.Datetime(
        string='Cargado el', readonly=True, default=fields.Datetime.now)
    upload_uid = fields.Many2one(
        'res.users', string='Cargado por', readonly=True,
        default=lambda self: self.env.user)

    # ------------------------------------------------------------------
    # Solo legajo
    # ------------------------------------------------------------------
    category = fields.Selection(
        [
            ('contrato', 'Contrato y alta'),
            ('identidad', 'Identidad'),
            ('estudios', 'Estudios y títulos'),
            ('salud', 'Salud y ART'),
            ('seguridad', 'Seguridad e higiene'),
            ('otros', 'Otros'),
        ],
        string='Categoría',
        default='otros',
    )
    date_expiry = fields.Date(
        string='Vence el',
        tracking=True,
        help='Para lo que caduca: libreta sanitaria, carnet, ART. Se puede '
             'filtrar por vencidos y por los que vencen este mes.',
    )
    is_expired = fields.Boolean(
        string='Vencido', compute='_compute_is_expired', search='_search_is_expired')

    # ------------------------------------------------------------------
    # Solo conducta disciplinaria
    # ------------------------------------------------------------------
    severity = fields.Selection(
        [
            ('llamado', 'Llamado de atención'),
            ('apercibimiento', 'Apercibimiento'),
            ('suspension', 'Suspensión'),
        ],
        string='Gravedad',
        tracking=True,
    )
    date_from = fields.Date(string='Suspensión desde', tracking=True)
    date_to = fields.Date(string='Suspensión hasta', tracking=True)
    notified = fields.Boolean(string='Notificado', tracking=True)
    signed = fields.Boolean(string='Firmado por el empleado', tracking=True)

    # ------------------------------------------------------------------
    @api.depends('attachment_ids')
    def _compute_attachment_count(self):
        for record in self:
            record.attachment_count = len(record.attachment_ids)

    @api.depends('date_expiry')
    def _compute_is_expired(self):
        hoy = fields.Date.context_today(self)

        for record in self:
            record.is_expired = bool(
                record.date_expiry and record.date_expiry < hoy)

    def _search_is_expired(self, operator, value):
        """`is_expired` no se almacena: sin esto el filtro no se puede usar."""
        if operator not in ('=', '!='):
            raise ValidationError('Filtro no soportado sobre "Vencido".')

        vencidos = [
            ('date_expiry', '!=', False),
            ('date_expiry', '<', fields.Date.context_today(self)),
        ]

        if bool(value) == (operator == '='):
            return vencidos

        # `!` es unario: sin el `&` explícito negaría solo la primera hoja y
        # el filtro de "no vencidos" traería cualquier cosa con fecha.
        return ['!', '&'] + vencidos

    @api.onchange('type')
    def _onchange_type(self):
        """Limpia lo que no aplica al tipo elegido.

        Sin esto, cambiar una sanción a legajo dejaba la gravedad y las
        fechas de suspensión guardadas pero invisibles en el formulario.
        """
        if self.type == 'legajo':
            self.severity = False
            self.date_from = False
            self.date_to = False
            self.notified = False
            self.signed = False
        else:
            self.category = False
            self.date_expiry = False

    @api.constrains('type', 'severity')
    def _check_severity(self):
        for record in self:
            if record.type == 'disciplina' and not record.severity:
                raise ValidationError(
                    'Indicá la gravedad de la sanción de %s.'
                    % (record.employee_id.name or 'el empleado'))

    @api.constrains('date_from', 'date_to')
    def _check_suspension_dates(self):
        for record in self:
            if record.date_from and record.date_to and record.date_to < record.date_from:
                raise ValidationError(
                    'La suspensión no puede terminar antes de empezar (%s).'
                    % (record.name or ''))

    def name_get(self):
        etiquetas = dict(self._fields['type'].selection)

        return [
            (record.id, '%s · %s' % (etiquetas.get(record.type, ''), record.name))
            for record in self
        ]
