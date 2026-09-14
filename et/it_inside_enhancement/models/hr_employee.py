# -*- coding: utf-8 -*-

from odoo import _, api, fields, models

LIVE_STATES = ('reserved', 'active')


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    it_assignment_ids = fields.One2many(
        'it.assignment',
        'employee_id',
        string='Productos / Servicios asignados'
    )

    it_asset_ids = fields.One2many(
        'it.asset',
        'employee_id',
        string='Equipos en su poder'
    )

    it_ticket_ids = fields.One2many(
        'it.ticket',
        'requester_employee_id',
        string='Tickets IT'
    )

    it_assignment_count = fields.Integer(
        string='Asignaciones vivas',
        compute='_compute_it_counts'
    )

    it_open_ticket_count = fields.Integer(
        string='Tickets abiertos',
        compute='_compute_it_counts'
    )

    @api.depends('it_assignment_ids.state', 'it_ticket_ids.is_closed')
    def _compute_it_counts(self):
        for employee in self:
            employee.it_assignment_count = len(
                employee.it_assignment_ids.filtered(
                    lambda a: a.state in LIVE_STATES
                )
            )
            employee.it_open_ticket_count = len(
                employee.it_ticket_ids.filtered(lambda t: not t.is_closed)
            )

    def action_open_it_assignments(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Asignado a %s') % self.name,
            'res_model': 'it.assignment',
            'view_mode': 'list,kanban,form',
            'domain': [('employee_id', '=', self.id)],
            'context': {
                'default_employee_id': self.id,
                'default_user_id': self.user_id.id,
                'search_default_live_assignments': 1,
            },
        }

    def action_deliver_it_kit(self):
        """Abre el asistente de entrega con esta persona ya cargada."""
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Entregar equipamiento a %s') % self.name,
            'res_model': 'it.assignment.batch',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_assigned_to': 'employee',
                'default_employee_id': self.id,
                'default_user_id': self.user_id.id,
            },
        }

    def action_open_it_tickets(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Tickets de %s') % self.name,
            'res_model': 'it.ticket',
            'view_mode': 'list,kanban,form',
            'domain': [('requester_employee_id', '=', self.id)],
            'context': {
                'default_requester_employee_id': self.id,
                'default_requester_user_id': self.user_id.id,
            },
        }
