# -*- coding: utf-8 -*-

from odoo import _, fields, models

from ..models.it_assignment import RETURN_CONDITIONS


class ItAssignmentReturn(models.TransientModel):
    _name = 'it.assignment.return'
    _description = 'Registrar devolución de una asignación'

    assignment_id = fields.Many2one(
        'it.assignment',
        string='Asignación',
        required=True,
        ondelete='cascade'
    )

    employee_id = fields.Many2one(
        related='assignment_id.employee_id',
        string='Empleado'
    )

    catalog_id = fields.Many2one(
        related='assignment_id.catalog_id',
        string='Producto / Servicio'
    )

    asset_id = fields.Many2one(
        related='assignment_id.asset_id',
        string='Equipo'
    )

    date_return = fields.Datetime(
        string='Fecha de devolución',
        required=True,
        default=fields.Datetime.now,
        help='Cambiala si estás registrando una devolución que ya ocurrió.'
    )

    condition = fields.Selection(
        RETURN_CONDITIONS,
        string='¿En qué condición vuelve?',
        required=True,
        default='ok',
        help='De esta respuesta sale el estado en el que queda el equipo.'
    )

    notes = fields.Text(
        string='Observaciones',
        help='Se agrega a las observaciones de la asignación.'
    )

    def action_confirm(self):
        self.ensure_one()

        self.assignment_id._apply_return(
            condition=self.condition,
            notes=self.notes,
            date_return=self.date_return,
        )

        return {'type': 'ir.actions.act_window_close'}
