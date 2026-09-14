# -*- coding: utf-8 -*-

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

LIVE_STATES = ('reserved', 'active')


class ItTicketLine(models.Model):
    _name = 'it.ticket.line'
    _description = 'Línea de Ticket IT'
    _order = 'ticket_id, sequence, id'

    ticket_id = fields.Many2one(
        'it.ticket',
        string='Ticket',
        required=True,
        ondelete='cascade',
        index=True
    )

    sequence = fields.Integer(
        string='Secuencia',
        default=10
    )

    catalog_id = fields.Many2one(
        'it.catalog',
        string='Producto / Servicio',
        required=True
    )

    catalog_type = fields.Selection(
        related='catalog_id.type',
        string='Tipo',
        store=True
    )

    requires_asset = fields.Boolean(
        related='catalog_id.requires_asset',
        string='Se entrega un equipo físico'
    )

    asset_id = fields.Many2one(
        'it.asset',
        string='Equipo sugerido',
        help='Opcional. Si se deja vacío se toma el primer equipo libre de '
             'ese producto.'
    )

    quantity = fields.Integer(
        string='Cantidad',
        default=1,
        required=True
    )

    description = fields.Char(
        string='Detalle'
    )

    assignment_ids = fields.One2many(
        'it.assignment',
        'ticket_line_id',
        string='Asignaciones generadas'
    )

    assignment_count = fields.Integer(
        string='Generadas',
        compute='_compute_state',
        store=True
    )

    state = fields.Selection([
        ('pending', 'Pendiente'),
        ('partial', 'Parcial'),
        ('done', 'Cubierta'),
        ('cancelled', 'Cancelada'),
    ], string='Estado', compute='_compute_state', store=True, default='pending')

    @api.depends('assignment_ids.state', 'quantity')
    def _compute_state(self):
        for line in self:
            live = line.assignment_ids.filtered(
                lambda a: a.state in LIVE_STATES
            )

            line.assignment_count = len(live)

            if live and len(live) >= line.quantity:
                line.state = 'done'
            elif live:
                line.state = 'partial'
            elif line.assignment_ids:
                line.state = 'cancelled'
            else:
                line.state = 'pending'

    @api.constrains('quantity')
    def _check_quantity(self):
        for line in self:
            if line.quantity < 1:
                raise ValidationError(
                    _('La cantidad de una línea debe ser al menos 1.')
                )

    @api.onchange('catalog_id')
    def _onchange_catalog_id(self):
        self.asset_id = False

    def _generate_assignments(self):
        """Crea las reservas que faltan para cubrir cada línea.

        Respeta la cantidad pedida: una línea de 5 notebooks genera 5
        asignaciones, no una. Si no alcanzan las unidades disponibles falla
        diciendo cuántas faltan, en vez de crear algunas y callarse.
        """
        Assignment = self.env['it.assignment']
        Asset = self.env['it.asset']
        created = Assignment
        taken_asset_ids = set()

        for line in self:
            ticket = line.ticket_id
            pending = line.quantity - len(line.assignment_ids.filtered(
                lambda a: a.state in LIVE_STATES
            ))

            if pending <= 0:
                continue

            assets = Asset.browse()

            if line.requires_asset:
                if line.asset_id and line.asset_id.is_available:
                    assets |= line.asset_id
                    taken_asset_ids.add(line.asset_id.id)

                missing = pending - len(assets)

                if missing > 0:
                    candidates = Asset.search([
                        ('catalog_id', '=', line.catalog_id.id),
                        ('is_available', '=', True),
                        ('id', 'not in', list(taken_asset_ids)),
                    ], limit=missing)

                    assets |= candidates
                    taken_asset_ids.update(candidates.ids)

                if len(assets) < pending:
                    raise UserError(_(
                        'No hay unidades suficientes de «%(catalog)s»: se '
                        'necesitan %(needed)s y hay %(available)s disponibles.'
                    ) % {
                        'catalog': line.catalog_id.display_name,
                        'needed': pending,
                        'available': len(assets),
                    })

            for index in range(pending):
                asset = assets[index] if line.requires_asset else Asset.browse()

                created |= Assignment.create({
                    'catalog_id': line.catalog_id.id,
                    'asset_id': asset.id if asset else False,
                    'employee_id': ticket.requester_employee_id.id,
                    'user_id': ticket.requester_user_id.id,
                    'ticket_id': ticket.id,
                    'ticket_line_id': line.id,
                    'state': 'reserved',
                    'date_reserved': fields.Datetime.now(),
                    'notes': line.description or ticket.subject,
                })

        return created

    def action_open_assignments(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Asignaciones de la línea'),
            'res_model': 'it.assignment',
            'view_mode': 'list,form',
            'domain': [('ticket_line_id', '=', self.id)],
        }
