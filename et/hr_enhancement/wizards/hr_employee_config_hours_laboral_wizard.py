# wizard/hr_employee_offboard_wizard.py
from odoo import api, fields, models, _
from odoo.exceptions import ValidationError

class HrEmployeeConfigHoursLaboralWizard(models.TransientModel):
    _name = 'hr.employee.config.hours.laboral.wizard'
    _description = 'Wizard Configurar Horas Laborales Empleado'

    employee_id = fields.Many2one('hr.employee', string="Empleado", required=True)
    dni = fields.Char(string="DNI", required=True)
    work_schedule_id = fields.Many2one(
        string='Horario de Trabajo',
        comodel_name='hr.work.schedule',
        ondelete='restrict',
    )
    # El empleado puede tener varios lectores, así que acá se agrega uno; la
    # lista completa se edita en la ficha.
    reader_codes = fields.Char(string="IDs de Lector actuales", readonly=True)
    reader_code = fields.Char(
        string="Agregar ID de Lector",
        help='Se suma a los que ya tiene. Para quitar o corregir los que ya '
             'están cargados, la lista está en la ficha del empleado.',
    )
    employee_type = fields.Selection(
        string='Tipo de Empleado',
        selection=[('eventual', 'Eventual'),
                   ('employee', 'Empleado')],
        default='employee')
    type_shift = fields.Selection([
        ('day', 'Turno Día'),
        ('night', 'Turno Noche'),
    ], string='Tipo de Turno', default='day', tracking=True)
    
    @api.model
    def default_get(self, fields):
        res = super().default_get(fields)
        emp = self.env['hr.employee'].browse(self._context.get('active_id'))
        if emp:
            res.update({
                'employee_id': emp.id,
                'dni': emp.dni,
                'work_schedule_id': emp.work_schedule_id.id,
                'type_shift': emp.type_shift,
                'reader_codes': ', '.join(emp.reader_ids.mapped('name')) or 'ninguno',
                'employee_type': emp.employee_type,
            })
        return res
    
    def action_confirm(self):
        self.ensure_one()
        emp = self.employee_id
        if not emp:
            raise ValidationError("No se encontró el empleado seleccionado.")
        emp.write({
            'dni': self.dni,
            'work_schedule_id': self.work_schedule_id.id,
            'type_shift': self.type_shift,
            'employee_type': self.employee_type,
        })

        code = (self.reader_code or '').strip()

        # Si el código ya está en otra ficha salta la unicidad del modelo,
        # que es lo que se quiere: dos empleados con el mismo lector hacen
        # que la marca entre en el que aparezca primero.
        if code and code not in emp.reader_ids.mapped('name'):
            self.env['hr.employee.reader'].create({
                'name': code,
                'employee_id': emp.id,
            })

        # Empleado Actualizado correctamente
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Empleado Actualizado'),
                'message': _('El empleado fue actualizado correctamente.'),
                'type': 'success',
                'sticky': False,
                'next': {'type': 'ir.actions.act_window_close'},
            }
        }

