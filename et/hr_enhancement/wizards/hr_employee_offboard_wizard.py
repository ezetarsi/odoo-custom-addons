# wizard/hr_employee_offboard_wizard.py
from odoo import api, fields, models, _
from odoo.exceptions import ValidationError

class HrEmployeeOffboardWizard(models.TransientModel):
    _name = 'hr.employee.offboard.wizard'
    _description = 'Wizard Dar de Baja Empleado'

    # Solo los que siguen en curso: el que ya está de baja no se puede dar
    # de baja otra vez.
    employee_id = fields.Many2one(
        'hr.employee', string="Empleado", required=True,
        domain="[('state', '!=', 'inactive')]")
    date = fields.Date(string="Fecha de baja", required=True, default=fields.Date.context_today)
    reason = fields.Selection([
        ('resignation', 'Renuncia'),
        ('termination', 'Despido'),
        ('end_contract', 'Fin de contrato'),
        ('mutual', 'Acuerdo mutuo'),
        ('retirement', 'Jubilación'),
        ('other', 'Otro'),
    ], string="Motivo", required=True, default='other')
    description = fields.Text(string="Descripción / Observaciones")

    def action_confirm(self):
        self.ensure_one()
        emp = self.employee_id

        # 1) dar de baja PRIMERO.
        #
        # El orden importa: antes se creaba el histórico y después se
        # cambiaba el estado dentro de un try/except que, si el write
        # fallaba, dejaba al empleado en 'active'. Resultado: una baja
        # registrada y el empleado figurando activo. Ahora si la baja no
        # se puede aplicar, la excepción corta acá y no queda histórico
        # huérfano. La validación del circuito vive en el modelo.
        emp.action_set_inactive(departure_date=self.date)

        # 2) recién ahí, el registro histórico
        self.env['hr.employee.offboard'].create({
            'employee_id': emp.id,
            'date': self.date,
            'reason': self.reason,
            'description': self.description,
            'user_id': self.env.user.id,
        })

        # 3) log en chatter del empleado
        emp.message_post(
            body=f"Baja registrada por {self.env.user.name} el {self.date}. "
                 f"Motivo: {dict(self._fields['reason'].selection).get(self.reason)}."
        )
        # Si TODOS los empleados fueron encontrados
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Baja completada'),
                'message': _('El empleado fue dado de baja correctamente.'),
                'type': 'success',
                'sticky': False,
                'next': {'type': 'ir.actions.act_window_close'},
            }
        }