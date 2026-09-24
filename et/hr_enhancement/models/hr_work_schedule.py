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

    work_site_id = fields.Many2one(
        'hr.work.site',
        string="Establecimiento",
        tracking=True,
        help="Sede a la que corresponde este horario. Sirve para saber cuál "
             "es cuál al asignarlo en la ficha, porque cada sede trabaja "
             "distinto: en Lavalle no se trabaja el sábado y en Depósito sí.\n\n"
             "El cálculo usa el horario que tiene cargado el empleado, no el "
             "de la sede donde fichó ese día: el de Depósito que un día va a "
             "Lavalle sigue teniendo su jornada."
    )

    # Va como marca propia y no deducido del establecimiento a propósito.
    # Atarlo a "si la sede es Lavalle" metería el nombre de una sede adentro
    # del cálculo de horas, y se rompería el día que abran otra sede o que
    # Lavalle empiece a trabajar los sábados. Así queda dicho en el horario,
    # que es donde se mira.
    works_saturday = fields.Boolean(
        string="Se trabaja el sábado",
        default=True,
        tracking=True,
        help="Sin tildar, el sábado no tiene hora de entrada pautada: el que "
             "venga igual cobra TODAS las horas al 100%, contadas desde la "
             "hora en que marcó y no desde una hora de inicio que no existe. "
             "Tampoco puede llegar tarde, porque no hay contra qué medirlo.\n\n"
             "Es el caso de Lavalle."
    )

    # Reglas del sábado: antes estaban fijas en el código de asistencias.
    #
    # `saturday_start_delay` se quitó: era un recargo sobre la hora de la
    # semana -"el sábado entra una hora más tarde"- y el sábado no funciona
    # así. Tiene su propio horario, que no es el de la semana corrido una
    # cantidad fija, y cada vez que cambiaba la hora de entrada normal el
    # sábado se movía solo sin que nadie lo pidiera.
    #
    # La columna sigue en la base -Odoo no la borra al sacar el campo del
    # modelo-, así que lo cargado no se perdió. El valor ya se pasó a la
    # hora fija: lo hace `_migrate_saturday_delay_to_hour`.
    saturday_start_hour = fields.Float(
        string="Sábado: Hora Inicio",
        tracking=True,
        help="Hora local de entrada de los sábados.\n\n"
             "En cero se usa la Hora Inicio (Normal), que es lo que pasa "
             "con un horario al que nadie le cargó la hora del sábado."
    )
    saturday_end_hour = fields.Float(
        string="Sábado: Hora Fin",
        default=12.0,
        tracking=True,
        help="Hora local hasta la que llega la jornada del sábado.\n\n"
             "Lo trabajado después de esa hora se paga aparte: al 50% en un "
             "horario común y al 100% en los eventuales y en los que tienen "
             "el sábado completo al 100%."
    )

    # A unos pocos -algunos de Administración- el sábado entero se les paga
    # al 100%. Al resto, la mañana del sábado les cuenta al 50%.
    #
    # Va en el horario y no en la ficha porque es una condición de la
    # jornada: se arma un horario con esta marca y se le asigna a quien
    # corresponda. Si estuviera en la persona habría que acordarse de
    # ponerlo en cada alta.
    saturday_as_holiday = fields.Boolean(
        string="Sábado completo al 100%",
        default=False,
        tracking=True,
        help="Todo el sábado se paga al 100%, desde la hora de entrada. Es "
             "el caso de Administración.\n\n"
             "Sin tildar -los operarios- el sábado se cumple como jornada: "
             "de la Hora Inicio a la Hora Fin del sábado son horas "
             "trabajadas normales, y recién lo que se hace después va al "
             "50%.\n\n"
             "El domingo y los feriados van al 100% para todos, tengan o no "
             "esta marca.\n\n"
             "No alcanza al turno noche: esa jornada tiene su propia regla "
             "y no recibe este beneficio."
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

    def _saturday_start(self):
        """Hora de entrada de los sábados.

        En cero cae en la hora de la semana: es lo que pasa con un horario
        que nadie configuró para el sábado, y evita que un cero accidental
        mande a todos a entrar a medianoche.

        Está acá y no repetido en cada cálculo porque lo usan el retraso,
        el reparto de horas y las ausencias, y si el respaldo no fuera el
        mismo en los tres, el mismo sábado se mediría distinto en cada uno.
        """
        self.ensure_one()

        return self.saturday_start_hour or self.hour_start

    @api.model
    def _migrate_saturday_delay_to_hour(self):
        """Pasa el recargo del sábado a la hora de entrada fija.

        Sin esto, al sacar `saturday_start_delay` todos los horarios
        quedarían con el sábado en cero, o sea entrando a la misma hora que
        el resto de la semana, que no es lo que estaba configurado.

        Corre una sola vez y se marca en `ir.config_parameter`: no puede
        apoyarse en que el origen quede vacío porque la columna vieja no se
        borra. Para rehacerla hay que borrar ese parámetro en Ajustes >
        Técnico > Parámetros del sistema.
        """
        parametros = self.env['ir.config_parameter'].sudo()
        clave = 'hr_enhancement.saturday_start_hour_migration_done'

        if parametros.get_param(clave):
            return

        # La columna vieja puede no existir en una base nueva, donde el
        # campo nunca llegó a crearse.
        self.env.cr.execute("""
            SELECT 1 FROM information_schema.columns
             WHERE table_name = 'hr_work_schedule'
               AND column_name = 'saturday_start_delay'
        """)

        if not self.env.cr.fetchone():
            parametros.set_param(clave, '1')
            return

        self.env.cr.execute("""
            UPDATE hr_work_schedule
               SET saturday_start_hour = COALESCE(hour_start, 0)
                                       + COALESCE(saturday_start_delay, 0)
             WHERE COALESCE(saturday_start_hour, 0) = 0
               AND COALESCE(hour_start, 0)
                 + COALESCE(saturday_start_delay, 0) > 0
        """)
        migrados = self.env.cr.rowcount

        if migrados:
            self.invalidate_cache(['saturday_start_hour'])
            _logger.info(
                'Sábado: %s horarios laborales pasaron del recargo a una hora '
                'de entrada fija. Conviene revisarla: el recargo venía con 1 '
                'hora por defecto aunque nadie lo hubiera configurado.',
                migrados)

        parametros.set_param(clave, '1')

    @api.constrains('hour_start', 'hour_end', 'hour_start_night', 'hour_end_night',
                    'saturday_end_hour', 'saturday_start_hour',
                    'early_leave_limit_hour')
    def _check_hour_ranges(self):
        for schedule in self:
            hours = {
                'Hora Inicio (Normal)': schedule.hour_start,
                'Hora Fin (Normal)': schedule.hour_end,
                'Hora Inicio (Noche)': schedule.hour_start_night,
                'Hora Fin (Noche)': schedule.hour_end_night,
                'Sábado: Hora Inicio': schedule.saturday_start_hour,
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

            if (schedule.saturday_start_hour and schedule.saturday_end_hour
                    and schedule.saturday_start_hour
                    >= schedule.saturday_end_hour):
                raise ValidationError(
                    'La Hora Fin del sábado debe ser posterior a la Hora '
                    'Inicio del sábado.'
                )
