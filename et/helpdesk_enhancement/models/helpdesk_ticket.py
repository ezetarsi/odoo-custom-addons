from odoo import models, fields, api, _
from odoo.exceptions import UserError


class HelpdeskTicket(models.Model):
    _name = 'helpdesk.ticket'
    _description = 'Ticket Helpdesk'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'priority desc, create_date desc'

    name = fields.Char(
        string='Número',
        required=True,
        copy=False,
        default=lambda self: _('Nuevo'),
        tracking=True
    )

    subject = fields.Char(
        string='Asunto',
        required=True,
        tracking=True
    )

    description = fields.Text(
        string='Descripción'
    )

    requester_user_id = fields.Many2one(
        'res.users',
        string='Usuario solicitante',
        default=lambda self: self.env.user,
        tracking=True,
        index=True
    )

    requester_employee_id = fields.Many2one(
        'hr.employee',
        string='Empleado solicitante',
        default=lambda self: self._default_employee(),
        tracking=True,
        index=True
    )

    assigned_user_id = fields.Many2one(
        'res.users',
        string='Responsable',
        tracking=True,
        index=True
    )

    type = fields.Selection([
        ('incident', 'Incidencia'),
        ('request', 'Solicitud'),
        ('assignment', 'Asignación'),
        ('return', 'Devolución'),
        ('maintenance', 'Mantenimiento'),
        ('change', 'Cambio'),
    ], string='Tipo', required=True, default='incident', tracking=True)

    priority = fields.Selection([
        ('0', 'Baja'),
        ('1', 'Normal'),
        ('2', 'Alta'),
        ('3', 'Urgente'),
    ], string='Prioridad', default='1', tracking=True)

    stage_id = fields.Many2one(
        'helpdesk.stage',
        string='Estado',
        default=lambda self: self._default_stage(),
        tracking=True,
        index=True
    )

    category_id = fields.Many2one(
        'helpdesk.category',
        string='Categoría',
        tracking=True
    )

    asset_id = fields.Many2one(
        'helpdesk.asset',
        string='Equipo / activo relacionado',
        tracking=True
    )

    catalog_id = fields.Many2one(
        'helpdesk.catalog',
        string='Producto / Servicio relacionado',
        tracking=True
    )

    line_ids = fields.One2many(
        'helpdesk.ticket.line',
        'ticket_id',
        string='Productos / Servicios solicitados'
    )

    assignment_ids = fields.One2many(
        'helpdesk.assignment',
        'ticket_id',
        string='Asignaciones generadas'
    )

    assignment_count = fields.Integer(
        string='Asignaciones',
        compute='_compute_assignment_count'
    )

    date_closed = fields.Datetime(
        string='Fecha de cierre',
        tracking=True
    )

    resolution = fields.Text(
        string='Resolución'
    )

    @api.model
    def _default_employee(self):
        return self.env['hr.employee'].search([
            ('user_id', '=', self.env.user.id)
        ], limit=1)

    @api.model
    def _default_stage(self):
        return self.env['helpdesk.stage'].search([], order='sequence asc', limit=1)

    @api.model
    def create(self, vals):
        if vals.get('name', _('Nuevo')) == _('Nuevo'):
            vals['name'] = self.env['ir.sequence'].next_by_code(
                'helpdesk.ticket'
            ) or _('Nuevo')
        return super().create(vals)

    def _compute_assignment_count(self):
        for record in self:
            record.assignment_count = len(record.assignment_ids)

    def action_generate_assignments(self):
        for ticket in self:
            if not ticket.requester_employee_id:
                raise UserError(_('Debe seleccionar un empleado solicitante.'))

            if not ticket.line_ids:
                raise UserError(_('Debe cargar al menos un producto o servicio en las líneas.'))

            for line in ticket.line_ids:
                line._generate_assignment()

    def action_set_asset_maintenance(self):
        for ticket in self:
            if not ticket.asset_id:
                raise UserError(_('Debe seleccionar un activo relacionado.'))

            ticket.asset_id.state = 'maintenance'

    def action_close(self):
        closed_stage = self.env['helpdesk.stage'].search([
            ('is_closed', '=', True)
        ], order='sequence asc', limit=1)

        for ticket in self:
            ticket.date_closed = fields.Datetime.now()
            if closed_stage:
                ticket.stage_id = closed_stage.id

    def action_open_assignments(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Asignaciones'),
            'res_model': 'helpdesk.assignment',
            'view_mode': 'tree,form',
            'domain': [('ticket_id', '=', self.id)],
            'context': {
                'default_ticket_id': self.id,
                'default_employee_id': self.requester_employee_id.id,
                'default_user_id': self.requester_user_id.id,
            },
        }



class HelpdeskTicketLine(models.Model):
    _name = 'helpdesk.ticket.line'
    _description = 'Línea de Ticket Helpdesk'

    ticket_id = fields.Many2one(
        'helpdesk.ticket',
        string='Ticket',
        required=True,
        ondelete='cascade',
        index=True
    )

    catalog_id = fields.Many2one(
        'helpdesk.catalog',
        string='Producto / Servicio',
        required=True
    )

    catalog_type = fields.Selection(
        related='catalog_id.type',
        string='Tipo',
        store=True
    )

    asset_id = fields.Many2one(
        'helpdesk.asset',
        string='Unidad física'
    )

    quantity = fields.Float(
        string='Cantidad',
        default=1
    )

    description = fields.Char(
        string='Detalle'
    )

    assignment_id = fields.Many2one(
        'helpdesk.assignment',
        string='Asignación generada',
        readonly=True
    )

    state = fields.Selection([
        ('pending', 'Pendiente'),
        ('assigned', 'Asignado'),
        ('cancelled', 'Cancelado'),
    ], string='Estado', default='pending')

    @api.onchange('catalog_id')
    def _onchange_catalog_id(self):
        for record in self:
            record.asset_id = False

    def _generate_assignment(self):
        for line in self:
            if line.state == 'assigned':
                continue

            ticket = line.ticket_id

            if not ticket.requester_employee_id:
                raise UserError(_('Debe seleccionar un empleado solicitante.'))

            asset = line.asset_id

            if line.catalog_id.requires_asset:
                if not asset:
                    asset = self.env['helpdesk.asset'].search([
                        ('catalog_id', '=', line.catalog_id.id),
                        ('state', '=', 'available'),
                    ], limit=1)

                if not asset:
                    raise UserError(_(
                        'No hay unidades disponibles para: %s'
                    ) % line.catalog_id.name)

            assignment = self.env['helpdesk.assignment'].create({
                'catalog_id': line.catalog_id.id,
                'asset_id': asset.id if asset else False,
                'employee_id': ticket.requester_employee_id.id,
                'user_id': ticket.requester_user_id.id if ticket.requester_user_id else False,
                'ticket_id': ticket.id,
                'notes': line.description or ticket.description,
            })

            line.write({
                'assignment_id': assignment.id,
                'state': 'assigned',
            })