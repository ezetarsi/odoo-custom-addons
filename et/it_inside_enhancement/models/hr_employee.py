from odoo import models, fields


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
        string='Activos físicos asignados'
    )

    it_assignment_count = fields.Integer(
        string='Asignaciones activas',
        compute='_compute_it_assignment_count'
    )

    def _compute_it_assignment_count(self):
        for employee in self:
            employee.it_assignment_count = len(
                employee.it_assignment_ids.filtered(lambda x: x.state == 'active')
            )

    def action_open_it_assignments(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': 'Asignaciones',
            'res_model': 'it.assignment',
            'view_mode': 'tree,form',
            'domain': [
                ('employee_id', '=', self.id),
                ('state', '=', 'active'),
            ],
            'context': {
                'default_employee_id': self.id,
            },
        }