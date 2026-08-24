# hr_enhancement/models/hr_work_schedule.py
from odoo import models, fields, api
from odoo.exceptions import ValidationError

class HrWorkSchedule(models.Model):
    _name = 'hr.work.schedule'
    _description = 'Rango de Horario Laboral'
    _inherit = ['mail.thread', 'mail.activity.mixin']

    name = fields.Char(string="Nombre", required=True, tracking=True)
    type = fields.Selection([
        ('employee', 'Empleado'),
        ('eventual', 'Eventual')
    ], string="Tipo", default="employee", required=True, tracking=True)
    hour_start = fields.Float(string="Hora Inicio (Normal)", required=True, tracking=True)
    hour_end = fields.Float(string="Hora Fin (Normal)", required=True, tracking=True)

    hour_start_night = fields.Float(string="Hora Inicio (Noche)", tracking=True)
    hour_end_night = fields.Float(string="Hora Fin (Noche)", tracking=True)

    # Reglas del sábado: antes estaban fijas en el código de asistencias.
    saturday_start_delay = fields.Float(
        string="Sábado: entra más tarde (h)",
        default=1.0,
        tracking=True,
        help="Horas que se le suman a la Hora Inicio los sábados. "
             "Con 1.0, si entra 07:00 de lunes a viernes, el sábado entra 08:00."
    )
    saturday_end_hour = fields.Float(
        string="Sábado: Hora Fin",
        default=12.0,
        tracking=True,
        help="Hora local hasta la que se liquida la jornada del sábado. "
             "Lo trabajado después de esa hora va a horas al 100%."
    )

    tolerance_minutes = fields.Integer(
        string="Tolerancia de entrada (min)",
        default=10,
        tracking=True,
        help="Minutos de gracia después de la hora de entrada antes de "
             "contar la marca como llegada tarde."
    )

    state = fields.Selection([
        ('active', 'Activo'),
        ('inactive', 'Inactivo')
    ], string="Estado", default="inactive", required=True, tracking=True)

    @api.constrains('type', 'state')
    def _check_unique_active_per_type(self):
        """Un solo horario activo por tipo de empleado.

        Antes esto era un _sql_constraints sobre la columna `tipo`, que no
        existe: PostgreSQL nunca llegó a crear el índice y la regla no se
        aplicaba. Se valida desde Python, que además da un mensaje claro.
        """
        for schedule in self:
            if schedule.state != 'active':
                continue

            duplicated = self.search_count([
                ('id', '!=', schedule.id),
                ('type', '=', schedule.type),
                ('state', '=', 'active'),
            ])

            if duplicated:
                raise ValidationError(
                    'Ya existe un horario laboral activo para el tipo "%s". '
                    'Desactive el anterior antes de activar este.'
                    % dict(self._fields['type'].selection).get(schedule.type)
                )

    @api.constrains('hour_start', 'hour_end', 'hour_start_night', 'hour_end_night',
                    'saturday_end_hour', 'saturday_start_delay')
    def _check_hour_ranges(self):
        for schedule in self:
            hours = {
                'Hora Inicio (Normal)': schedule.hour_start,
                'Hora Fin (Normal)': schedule.hour_end,
                'Hora Inicio (Noche)': schedule.hour_start_night,
                'Hora Fin (Noche)': schedule.hour_end_night,
                'Sábado: Hora Fin': schedule.saturday_end_hour,
            }

            for label, value in hours.items():
                if value and not (0.0 <= value < 24.0):
                    raise ValidationError(
                        'El campo "%s" debe estar entre 0 y 24 horas.' % label
                    )

            if schedule.hour_end and schedule.hour_start >= schedule.hour_end:
                raise ValidationError(
                    'La Hora Fin (Normal) debe ser posterior a la Hora Inicio.'
                )
