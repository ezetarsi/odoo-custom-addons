# hr_enhancement/models/hr_work_schedule.py
import logging

from odoo import models, fields, api
from odoo.exceptions import ValidationError

_logger = logging.getLogger(__name__)


class HrWorkSchedule(models.Model):
    _name = 'hr.work.schedule'
    _description = 'Rango de Horario Laboral'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'sequence, id'

    sequence = fields.Integer(string="Secuencia", default=10)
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

    # El espejo de la tolerancia de entrada, del lado de la salida.
    #
    # Va como hora y no como minutos de gracia sobre `hour_end` porque es
    # así como se piensa el límite en la práctica: "antes de las 17:45 es
    # salida anticipada". Con un margen habría que hacer la cuenta mental
    # cada vez que alguien quiere saber desde cuándo puede irse.
    early_leave_limit_hour = fields.Float(
        string="Salida anticipada antes de (h)",
        default=17.75,
        tracking=True,
        help="Hora local a partir de la cual la salida es normal. Salir "
             "antes cuenta como salida anticipada.\n\n"
             "En cero se apaga el control: no se marca ninguna salida como "
             "anticipada para este horario."
    )

    state = fields.Selection([
        ('active', 'Activo'),
        ('inactive', 'Inactivo')
    ], string="Estado", default="inactive", required=True, tracking=True)

    is_default = fields.Boolean(
        string="Horario por defecto",
        tracking=True,
        help="El que se aplica cuando la asistencia no tiene un horario "
             "propio: siempre en los eventuales, y en los fijos que no "
             "tienen uno cargado en la ficha. Uno solo por tipo."
    )

    @api.constrains('type', 'state', 'is_default')
    def _check_unique_default_per_type(self):
        """Un solo horario POR DEFECTO por tipo. Activos, los que hagan falta.

        Antes la regla era "un solo activo por tipo", que impedía tener
        varios horarios cargados a la vez. Lo que no puede estar duplicado
        es el que se usa como respaldo: si hubiera dos marcados, cuál aplica
        saldría del orden de la tabla.
        """
        for schedule in self:
            if not (schedule.is_default and schedule.state == 'active'):
                continue

            duplicated = self.search_count([
                ('id', '!=', schedule.id),
                ('type', '=', schedule.type),
                ('state', '=', 'active'),
                ('is_default', '=', True),
            ])

            if duplicated:
                raise ValidationError(
                    'Ya hay un horario laboral por defecto para el tipo "%s". '
                    'Desmarque el anterior antes de marcar este. Activos '
                    'puede haber todos los que necesite.'
                    % dict(self._fields['type'].selection).get(schedule.type)
                )

    @api.model
    def _get_default_for_type(self, employee_type):
        """Horario que aplica cuando la asistencia no tiene uno propio.

        Prefiere el marcado por defecto. Si no hay ninguno marcado -porque
        alguien lo desmarcó- cae en el primer activo del tipo por secuencia,
        que es lo que hacía antes de que se pudieran cargar varios. Sin este
        respaldo, sacar la marca dejaría a los eventuales sin horario y sin
        cálculo de horas.
        """
        domain = [('type', '=', employee_type), ('state', '=', 'active')]

        return (
            self.search(domain + [('is_default', '=', True)], limit=1)
            or self.search(domain, limit=1)
        )

    @api.model
    def _mark_missing_default_schedules(self):
        """Marca el horario por defecto en los tipos donde no haya ninguno.

        Es lo que ordena las bases que venían de la regla vieja, donde el
        respaldo era "el único activo" y no hacía falta marcarlo. Corre en
        cada actualización y es idempotente: solo toca un tipo que tenga
        horarios activos y ninguno marcado.
        """
        for employee_type, label in self._fields['type'].selection:
            domain = [('type', '=', employee_type), ('state', '=', 'active')]

            if self.search_count(domain + [('is_default', '=', True)]):
                continue

            first = self.search(domain, limit=1)

            if first:
                first.is_default = True
                _logger.info(
                    'Horario laboral por defecto del tipo %s: %s.',
                    label, first.name)

    @api.constrains('hour_start', 'hour_end', 'hour_start_night', 'hour_end_night',
                    'saturday_end_hour', 'saturday_start_delay',
                    'early_leave_limit_hour')
    def _check_hour_ranges(self):
        for schedule in self:
            hours = {
                'Hora Inicio (Normal)': schedule.hour_start,
                'Hora Fin (Normal)': schedule.hour_end,
                'Hora Inicio (Noche)': schedule.hour_start_night,
                'Hora Fin (Noche)': schedule.hour_end_night,
                'Sábado: Hora Fin': schedule.saturday_end_hour,
                'Salida anticipada antes de': schedule.early_leave_limit_hour,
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
