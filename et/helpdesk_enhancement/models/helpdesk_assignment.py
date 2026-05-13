from odoo import models, fields, api, _
from odoo.exceptions import UserError


class HelpdeskAssignment(models.Model):
    _name = 'helpdesk.assignment'
    _description = 'Asignación de Producto / Servicio'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'date_assign desc, id desc'

    name = fields.Char(
        string='Referencia',
        required=True,
        copy=False,
        default=lambda self: _('Nuevo'),
        tracking=True
    )

    catalog_id = fields.Many2one(
        'helpdesk.catalog',
        string='Producto / Servicio',
        required=True,
        tracking=True,
        index=True
    )

    catalog_type = fields.Selection(
        related='catalog_id.type',
        string='Tipo',
        store=True
    )

    asset_id = fields.Many2one(
        'helpdesk.asset',
        string='Unidad física',
        tracking=True,
        index=True
    )

    employee_id = fields.Many2one(
        'hr.employee',
        string='Empleado',
        required=True,
        tracking=True,
        index=True
    )

    user_id = fields.Many2one(
        'res.users',
        string='Usuario',
        tracking=True,
        index=True
    )

    ticket_id = fields.Many2one(
        'helpdesk.ticket',
        string='Ticket origen',
        tracking=True
    )

    date_assign = fields.Datetime(
        string='Fecha de asignación',
        default=fields.Datetime.now,
        required=True,
        tracking=True
    )

    date_return = fields.Datetime(
        string='Fecha de devolución',
        tracking=True
    )

    state = fields.Selection([
        ('active', 'Activa'),
        ('returned', 'Devuelta'),
        ('cancelled', 'Cancelada'),
    ], string='Estado', default='active', tracking=True)

    notes = fields.Text(
        string='Observaciones'
    )

    @api.model
    def create(self, vals):
        if vals.get('name', _('Nuevo')) == _('Nuevo'):
            vals['name'] = self.env['ir.sequence'].next_by_code(
                'helpdesk.assignment'
            ) or _('Nuevo')

        record = super().create(vals)

        if record.catalog_id.requires_asset and not record.asset_id:
            raise UserError(_('Este producto requiere una unidad física.'))

        if record.asset_id:
            if record.asset_id.state != 'available':
                raise UserError(_('La unidad física seleccionada no está disponible.'))

            record.asset_id.write({
                'state': 'assigned',
                'employee_id': record.employee_id.id,
                'user_id': record.user_id.id if record.user_id else False,
            })

        return record

    def action_return(self):
        for record in self:
            if record.state != 'active':
                raise UserError(_('Solo puede devolver asignaciones activas.'))

            record.write({
                'state': 'returned',
                'date_return': fields.Datetime.now(),
            })

            if record.asset_id:
                record.asset_id.write({
                    'state': 'available',
                    'employee_id': False,
                    'user_id': False,
                })

    def action_cancel(self):
        for record in self:
            if record.state != 'active':
                raise UserError(_('Solo puede cancelar asignaciones activas.'))

            record.write({
                'state': 'cancelled',
                'date_return': fields.Datetime.now(),
            })

            if record.asset_id:
                record.asset_id.write({
                    'state': 'available',
                    'employee_id': False,
                    'user_id': False,
                })