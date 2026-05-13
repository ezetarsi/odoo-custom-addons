from odoo import models, fields, api, _
from odoo.exceptions import UserError


class HelpdeskAsset(models.Model):
    _name = 'helpdesk.asset'
    _description = 'Unidad Física Helpdesk'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'name'

    name = fields.Char(
        string='Referencia',
        required=True,
        tracking=True
    )

    catalog_id = fields.Many2one(
        'helpdesk.enhancement.catalog',
        string='Producto',
        required=True,
        tracking=True,
        index=True
    )

    serial_number = fields.Char(
        string='Número de Serie / IMEI',
        tracking=True,
        index=True
    )

    employee_id = fields.Many2one(
        'hr.employee',
        string='Empleado asignado',
        tracking=True,
        index=True
    )

    user_id = fields.Many2one(
        'res.users',
        string='Usuario asignado',
        tracking=True,
        index=True
    )

    state = fields.Selection([
        ('available', 'Disponible'),
        ('assigned', 'Asignado'),
        ('maintenance', 'En mantenimiento'),
        ('lost', 'Perdido'),
        ('retired', 'Retirado'),
    ], string='Estado', default='available', tracking=True)

    assignment_ids = fields.One2many(
        'helpdesk.enhancement.assignment',
        'asset_id',
        string='Historial de asignaciones'
    )

    notes = fields.Text(
        string='Notas'
    )

    _sql_constraints = [
        (
            'serial_number_unique',
            'unique(serial_number)',
            'El número de serie / IMEI ya existe.'
        )
    ]

    def action_set_available(self):
        for record in self:
            active_assignment = self.env['helpdesk.enhancement.assignment'].search([
                ('asset_id', '=', record.id),
                ('state', '=', 'active'),
            ], limit=1)

            if active_assignment:
                raise UserError(_('No puede colocar disponible un activo con asignación activa.'))

            record.write({
                'state': 'available',
                'employee_id': False,
                'user_id': False,
            })

    def action_set_maintenance(self):
        for record in self:
            record.state = 'maintenance'

    def action_set_retired(self):
        for record in self:
            active_assignment = self.env['helpdesk.enhancement.assignment'].search([
                ('asset_id', '=', record.id),
                ('state', '=', 'active'),
            ], limit=1)

            if active_assignment:
                raise UserError(_('No puede retirar un activo que está asignado.'))

            record.state = 'retired'