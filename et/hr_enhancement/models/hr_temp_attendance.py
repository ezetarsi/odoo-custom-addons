from odoo import models, fields, api
from odoo.exceptions import ValidationError
from datetime import date


class HrTempAttendance(models.Model):
    _name = 'hr.temp.attendance'
    _description = 'Temporary Attendance'

    # SIN dominio por estado: es una bitácora que escribe el sistema cuando
    # una marca no se pudo aplicar, y uno de esos motivos es justamente que
    # el empleado figura dado de baja.
    employee_id = fields.Many2one('hr.employee', string='Employee', required=True)
    check_date = fields.Datetime(string='Check Fecha', required=True)
    employee_type = fields.Selection(related='employee_id.employee_type', string='Tipo de Empleado', store=True)
    employee_type_shift = fields.Selection(related='employee_id.type_shift', string='Turno Asignado', store=True)
    notes = fields.Text(string='Notas')
