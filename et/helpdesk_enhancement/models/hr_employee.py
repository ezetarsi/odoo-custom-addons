from odoo import models, fields


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    helpdesk_assignment_ids = fields.One2many(
        'helpdesk.enhancement.assignment',
        'employee_id',
        string='Productos / Servicios asignados'
    )

    helpdesk_asset_ids = fields.One2many(
        'helpdesk.enhancement.asset',
        'employee_id',
        string='Activos físicos asignados'
    )

    helpdesk_assignment_count = fields.Integer(
        string='Asignaciones activas',
        compute='_compute_helpdesk_assignment_count'
    )

    def _compute_helpdesk_assignment_count(self):
        for employee in self:
            employee.helpdesk_assignment_count = len(
                employee.helpdesk_assignment_ids.filtered(lambda x: x.state == 'active')
            )

    def action_open_helpdesk_assignments(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': 'Asignaciones',
            'res_model': 'helpdesk.enhancement.assignment',
            'view_mode': 'tree,form',
            'domain': [
                ('employee_id', '=', self.id),
                ('state', '=', 'active'),
            ],
            'context': {
                'default_employee_id': self.id,
            },
        }