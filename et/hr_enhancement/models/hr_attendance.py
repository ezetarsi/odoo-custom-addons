import logging
import re

from datetime import time, datetime, timedelta

import pytz

from odoo import models, fields, api, exceptions, _
from odoo.exceptions import ValidationError
from odoo.tools import format_datetime

_logger = logging.getLogger(__name__)

# Zona horaria de referencia cuando el empleado no tiene una configurada.
DEFAULT_TZ = 'America/Argentina/Buenos_Aires'

# Etiquetas cortas para las tarjetas del kanban
DAY_LABELS = ['Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb', 'Dom']

# Tipos de ingreso que NO son una marca real: se guardan con entrada igual
# a salida y cero horas para que el día no quede como un hueco. Ninguno
# cuenta como jornada trabajada, ninguno se recalcula y ninguno puede
# recibir la marca del lector como si fuera su salida.
ABSENCE_INCOME_TYPES = ('F', 'L', 'J')

# Los campos de los que sale el retraso. Si cambia alguno en una marca que
# ya existe, `write` vuelve a sacar el tipo de ingreso. El cálculo del
# retraso depende de esta misma tupla: así no puede pasar que uno se
# recalcule y el otro no.
TYPE_INCOME_TRIGGERS = ('check_in', 'employee_id', 'employee_type',
                        'employee_type_shift')


class HrAttendance(models.Model):
    _inherit = 'hr.attendance'

    # Alias de clase para que el resto del módulo lo lea sin importar este
    # archivo: `self.env['hr.attendance'].ABSENCE_INCOME_TYPES`.
    ABSENCE_INCOME_TYPES = ABSENCE_INCOME_TYPES

    overtime = fields.Float(
        string='Horas al 50%/Extra',
        compute="_compute_worked_hours",
        help="Horas extras del día (sin decimales, regla 30m -> 1h por tramo).",
        store=True
    )
    holiday_hours = fields.Float(
        string='Horas al 100%/Feriados/Sábados',
        compute="_compute_worked_hours",
        help="Horas trabajadas en feriados/Sábados después del medio día.",
        store=True
    )
    hours_late = fields.Float(
        string='Horas de retraso',
        store=True,
        compute="_compute_hours_late",
        help='Horas de retraso contra la hora de entrada del horario laboral, '
             'descontando la tolerancia configurada.'
    )
    # El espejo de `hours_late`, del lado de la salida.
    #
    # Almacenado e indexado porque el reporte lo cuenta por empleado y por
    # área: sin store no se puede ni filtrar ni agrupar.
    early_leave = fields.Boolean(
        string='Salida anticipada',
        store=True,
        index=True,
        compute="_compute_early_leave",
        help='La salida se registró antes del límite configurado en el '
             'horario laboral.'
    )
    hours_early_leave = fields.Float(
        string='Horas de salida anticipada',
        store=True,
        compute="_compute_early_leave",
        help='Cuánto antes del límite se fue. Cero si salió en horario o '
             'después.'
    )
    # Foto del empleado al momento de la marca, NO campos `related`.
    #
    # Como related almacenados, cambiarle el turno a alguien reescribía el
    # valor en TODAS sus asistencias viejas: una marca de cuando hacía el
    # turno día pasaba a figurar como noche. Y como el cálculo de horas leía
    # el turno actual del empleado, el primer "Recalcular" evaluaba esas
    # marcas contra el horario equivocado.
    #
    # Se copian una vez, al crear, y no se vuelven a tocar. El turno vigente
    # sigue estando en la ficha (`employee_id.type_shift`); acá queda el que
    # tenía cuando fichó.
    employee_type = fields.Selection(
        # Se toma la del empleado: es el campo nativo con `selection_add`, y
        # si acá se listaran solo empleado/eventual, copiar el tipo de una
        # ficha con otro valor nativo reventaría al guardar.
        selection=lambda self: self.env['hr.employee']._fields[
            'employee_type']._description_selection(self.env),
        string='Tipo de Empleado',
        index=True,
        help='El que tenía el empleado cuando se registró esta marca.',
    )
    employee_type_shift = fields.Selection(
        selection=[('day', 'Turno Día'), ('night', 'Turno Noche')],
        string='Turno Asignado',
        index=True,
        help='El turno que tenía el empleado cuando se registró esta marca. '
             'Si después cambia de turno, esto no se modifica.',
    )
    # DÓNDE se fichó, que no siempre es el establecimiento de la ficha: hay
    # gente de Depósito que un día va a Lavalle y marca ahí. Es una foto del
    # momento, igual que el tipo y el turno: se completa al crear y no se
    # vuelve a tocar, así que cambiarle la sede al empleado no reescribe
    # dónde estuvo el mes pasado.
    #
    # Lo llena la API con el lector que mandó la marca. En la carga a mano y
    # en la importación cae el establecimiento habitual del empleado, que es
    # lo más probable.
    work_site_id = fields.Many2one(
        'hr.work.site',
        string='Establecimiento de la marca',
        index=True,
        ondelete='set null',
        help='Dónde se registró la marca. Puede no coincidir con el '
             'establecimiento habitual del empleado.')

    # Sin `store` a propósito: es una comparación contra el establecimiento
    # ACTUAL de la ficha, así que guardarla obligaría a recalcular todo el
    # histórico de la persona cada vez que RRHH le cambia la sede.
    off_site = fields.Boolean(
        string='Fichó fuera de sus sedes',
        compute='_compute_off_site',
        help='La marca se registró en un establecimiento que el empleado no '
             'tiene asignado, ni como principal ni entre los asignados.')

    blocked = fields.Boolean(string='Bloqueado', default=False)
    create_lector = fields.Boolean(string='Creado por Lector', default=False)
    justification = fields.Text(string='Justificación')
    day_of_week = fields.Selection(
        selection=[
            ('0', 'Lunes'),
            ('1', 'Martes'),
            ('2', 'Miércoles'),
            ('3', 'Jueves'),
            ('4', 'Viernes'),
            ('5', 'Sábado'),
            ('6', 'Domingo')
        ],
        string='Día Trabajado',
        store=True,
        compute='_compute_day_of_week'
    )
    # Solo para mostrar en el kanban: no se guardan
    check_in_time = fields.Char(
        string='Hora de entrada', compute='_compute_display_times')
    check_out_time = fields.Char(
        string='Hora de salida', compute='_compute_display_times')
    check_in_day = fields.Char(
        string='Día', compute='_compute_display_times')
    check_in_date = fields.Date(
        string='Fecha de entrada',
        store=True,
        index=True,
        compute='_compute_check_in_date',
        help='Día local de la entrada. Es un campo propio y no un filtro '
             'sobre `check_in` porque ese compara en UTC: con las 3 horas '
             'de diferencia, "hoy" arrancaría a las 21:00 del día anterior '
             'y una entrada nocturna caería en el día equivocado.'
    )
    check_in_fortnight = fields.Char(
        string='Quincena',
        store=True,
        index=True,
        compute='_compute_check_in_fortnight',
        help='Quincena calendario de la fecha de entrada: del 1 al 15 y del '
             '16 a fin de mes. Sirve para agrupar en la lista de asistencias.'
    )
    type_income = fields.Selection(
        selection=[
            ('P', 'Presente'),
            ('PT', 'Presente Tarde'),
            ('F', 'Falta'),
            ('L', 'Licencia'),
            ('J', 'Ausencia Justificada')],
        string='Tipo de Ingreso',
        default='P',
        index=True,
        help='Se marca solo como "Presente Tarde" cuando la entrada supera la '
             'tolerancia del horario laboral: al registrarla y cada vez que '
             'se corrige la hora de entrada. Se puede cambiar a mano, pero '
             'una corrección posterior de la entrada lo vuelve a calcular; '
             'para justificar una llegada tarde se carga un permiso. Las '
             'faltas, licencias y ausencias justificadas nunca se pisan.\n'
             '"Licencia" lo pone el sistema al aprobar una licencia.\n'
             '"Ausencia Justificada" lo pone un permiso de día completo. '
             'Ninguna de las dos cuenta como día trabajado ni como falta.')

    # Licencia que justifica esta ausencia. La escribe `hr.license` al
    # aprobarse; `cascade` hace que borrar la licencia se lleve sus días.
    license_id = fields.Many2one(
        'hr.license',
        string='Licencia',
        ondelete='cascade',
        index=True,
        readonly=True,
        help='Licencia aprobada que justifica la ausencia de este día.')
    license_type_id = fields.Many2one(
        related='license_id.license_type_id',
        string='Tipo de Licencia',
        store=True,
        readonly=True)
    # Permiso de día completo que justifica esta ausencia. Mismo mecanismo
    # que `license_id`, pero del lado de hr.absence.
    absence_id = fields.Many2one(
        'hr.absence',
        string='Permiso',
        ondelete='cascade',
        index=True,
        readonly=True,
        help='Permiso de día completo que justifica la ausencia de este día.')
    was_unjustified = fields.Boolean(
        string='Era una falta',
        default=False,
        readonly=True,
        help='Marca las faltas que una licencia o un permiso cargados '
             'después justificaron. Si esa licencia o permiso se cae, el día '
             'vuelve a ser una falta en vez de desaparecer.')

    # Permisos parciales del día. No es una relación guardada: se resuelve
    # por empleado y fecha, así el permiso y la marca se encuentran sin
    # importar cuál de los dos se cargó primero.
    absence_ids = fields.Many2many(
        'hr.absence',
        string='Permisos del día',
        compute='_compute_absence_ids')
    late_justified = fields.Boolean(
        string='Tarde justificado',
        compute='_compute_absence_ids',
        help='Tiene un permiso de llegada tarde para ese día, así que el '
             'retraso no se le computa como llegada tarde.')

    absence_reason = fields.Char(
        string='Motivo de la ausencia',
        compute='_compute_absence_reason',
        help='Por qué la persona no está o por qué no cumplió la jornada '
             'completa: el motivo de la licencia, del permiso, o la '
             'justificación cargada en la falta.')
    # La entrada deja de ser obligatoria a nivel modelo.
    #
    # Es para el caso de quien no ficha al llegar y su primera marca del día
    # es la de la salida: inventarle una hora de entrada le fabricaría horas
    # trabajadas, así que se guarda VACÍA y queda a la vista que hay que
    # completarla. El `default` nativo (ahora) se conserva, así que solo
    # queda vacía cuando se manda `check_in=False` explícitamente; y las
    # vistas la siguen pidiendo obligatoria para la carga a mano.
    check_in = fields.Datetime(required=False)

    no_checkin = fields.Boolean(
        string='No Marcó Entrada', default=False, tracking=True,
        help='La jornada se registró desde la marca de salida porque la '
             'persona no fichó al entrar. Falta cargar la hora real de '
             'entrada: hasta entonces no computa horas trabajadas.')
    no_checkout = fields.Boolean(string='No Marcó Salida', default=False, tracking=True)
    auto_checkout = fields.Boolean(string='Salida Automática', default=False, tracking=True)
    checkin_origin = fields.Selection([
        ('manual', 'Manual'),
        ('reader_face', 'Lector Facial'),
        ('reader_finger', 'Lector Huella'),
        ('auto', 'Automático'),
    ], string='Origen de Entrada', default='manual', tracking=True)
    checkout_origin = fields.Selection([
        ('manual', 'Manual'),
        ('reader_face', 'Lector Facial'),
        ('reader_finger', 'Lector Huella'),
        ('auto', 'Automático'),
    ], string='Origen de Salida', tracking=True)

    # ===================== HORARIO Y ZONA HORARIA =====================
    def _work_tz(self):
        """Zona horaria con la que se interpretan los horarios laborales.

        Es la de la EMPRESA, y a propósito NO la del empleado ni la del
        usuario conectado:

        * `hr.employee.tz` es una preferencia personal heredada del recurso.
          Los eventuales que da de alta el lector nacen con 'UTC', y con eso
          un horario de entrada de 07:00 se leía como 07:00 UTC —las 04:00
          en Argentina—, así que a alguien que fichaba 07:00 en punto se le
          calculaban 2,83 h de retraso y entraba como "Presente Tarde".
        * `env.user.tz` haría que un campo calculado y almacenado dependa de
          quién dispara el recálculo: el mismo registro daría distinto según
          el usuario.
        """
        tz_name = self.env.company.partner_id.tz or DEFAULT_TZ

        try:
            return pytz.timezone(tz_name)
        except pytz.UnknownTimeZoneError:
            _logger.warning(
                'Zona horaria desconocida "%s", se usa %s.', tz_name, DEFAULT_TZ
            )
            return pytz.timezone(DEFAULT_TZ)

    def _to_local(self, dt_utc, tz):
        """Datetime UTC de Odoo -> datetime local con zona."""
        return pytz.utc.localize(dt_utc).astimezone(tz)

    def _local_to_utc(self, local_naive, tz):
        """Datetime local sin zona -> UTC sin zona, como lo guarda Odoo."""
        return tz.localize(local_naive).astimezone(pytz.utc).replace(tzinfo=None)

    def _schedule_dt(self, local_date, hour_float, tz):
        """Momento en UTC de la hora local `hour_float` del día indicado.

        Se calcula sumando las horas a la medianoche local en vez de
        armar un `time`, así los valores de 24 o más (turnos que cruzan la
        medianoche) pasan al día siguiente en lugar de recortarse.
        """
        base = datetime.combine(local_date, time(0, 0))
        local_naive = base + timedelta(hours=float(hour_float or 0.0))
        return self._local_to_utc(local_naive, tz)

    def _get_work_schedule(self):
        """Horario laboral que le aplica a esta asistencia.

        Los fijos usan el horario cargado en su ficha; los eventuales (y
        cualquier fijo sin horario propio) usan el marcado por defecto para
        el tipo. Puede haber varios horarios activos a la vez, así que el
        respaldo no puede ser "el primero que aparezca".
        """
        self.ensure_one()
        employee = self.employee_id

        # El TIPO sale de la foto de la marca; el horario en sí se lee
        # vigente a propósito: si RRHH corrige las horas de un horario
        # laboral y recalcula, la corrección tiene que aplicarse.
        if self.employee_type != 'eventual' and employee.work_schedule_id:
            return employee.work_schedule_id

        return self.env['hr.work.schedule']._get_default_for_type(
            self.employee_type)

    # ===================== CÁLCULOS =====================
    @api.depends('check_in')
    def _compute_day_of_week(self):
        for rec in self:
            if rec.check_in:
                # Misma zona que el resto del cálculo: context_timestamp usa
                # la del usuario conectado y el valor guardado cambiaría
                # según quién dispare el recálculo.
                local_dt = rec._to_local(rec.check_in, rec._work_tz())
                rec.day_of_week = str(local_dt.weekday())
            else:
                rec.day_of_week = False

    @api.depends('check_in', 'check_out', 'employee_id')
    def _compute_display_times(self):
        """Textos cortos para el kanban.

        Se calculan acá y no en la plantilla porque el widget de fecha y
        hora de Odoo 15 no acepta un formato propio: mostraría la fecha
        completa en las dos puntas y la tarjeta quedaría ilegible.
        """
        for rec in self:
            tz = rec._work_tz()

            if rec.check_in:
                local_in = rec._to_local(rec.check_in, tz)
                rec.check_in_time = local_in.strftime('%H:%M')
                rec.check_in_day = '%s %s' % (
                    DAY_LABELS[local_in.weekday()],
                    local_in.strftime('%d/%m'),
                )
            else:
                rec.check_in_time = ''
                rec.check_in_day = ''

            if rec.check_out:
                rec.check_out_time = rec._to_local(
                    rec.check_out, tz).strftime('%H:%M')
            else:
                rec.check_out_time = ''

    @api.onchange('employee_id')
    def _onchange_employee_id_snapshot(self):
        """Muestra el tipo y el turno al elegir el empleado en el formulario.

        El valor definitivo lo fija `create`; esto es para que quien carga
        una asistencia a mano vea contra qué turno se va a calcular antes de
        guardar.
        """
        for record in self:
            if record.employee_id:
                record.employee_type = record.employee_id.employee_type
                record.employee_type_shift = record.employee_id.type_shift

    @api.depends('check_in', 'check_out', 'employee_id')
    def _compute_check_in_date(self):
        for rec in self:
            # Sin entrada -la jornada se registró desde la salida porque la
            # persona no fichó al llegar- el día lo define la salida. Si
            # quedara vacío, el registro no pertenecería a ninguna fecha y
            # se caería del resumen del día, de los listados y del registro
            # automático de faltas, que filtran por este campo.
            momento = rec.check_in or rec.check_out

            rec.check_in_date = (
                rec._to_local(momento, rec._work_tz()).date()
                if momento else False
            )

    @api.depends('check_in_date')
    def _compute_check_in_fortnight(self):
        """Quincena calendario de la entrada: 1-15 y 16-fin de mes.

        La etiqueta arranca con año-mes para que el agrupado quede en orden
        cronológico, ya que Odoo ordena los grupos de un Char alfabéticamente.
        """
        for rec in self:
            # Se apoya en `check_in_date`, que ya es la fecha local y cubre
            # el caso de la jornada sin entrada.
            local_date = rec.check_in_date

            if not local_date:
                rec.check_in_fortnight = False
                continue

            half = '1ª' if local_date.day <= 15 else '2ª'

            rec.check_in_fortnight = '%04d-%02d · %s quincena' % (
                local_date.year, local_date.month, half
            )

    # Además de la entrada y el empleado, el tipo y el turno de la marca: el
    # cálculo los lee -el turno decide contra qué hora de entrada se mide y
    # el tipo, qué horario aplica- y un almacenado que lee un campo sin
    # depender de él queda viejo en cuanto ese campo cambia.
    @api.depends(*TYPE_INCOME_TRIGGERS)
    def _compute_hours_late(self):
        for att in self:
            att.hours_late = 0.0

            if not (att.check_in and att.employee_id):
                continue

            schedule = att._get_work_schedule()

            if not schedule:
                continue

            tz = att._work_tz()
            local_date = att._to_local(att.check_in, tz).date()
            dow = local_date.weekday()

            # El turno de la marca, no el que el empleado tenga hoy: si
            # cambió de día a noche, sus asistencias viejas se siguen
            # midiendo contra el turno que hacía entonces.
            if att.employee_type_shift == 'night':
                # La jornada nocturna puede haber arrancado el día anterior.
                # Se toma el inicio de turno más cercano a la marca: así una
                # entrada de madrugada se compara contra el turno que empezó
                # la noche previa, y una entrada unos minutos antes del turno
                # no se cuenta como un día entero de retraso.
                start_dt = min(
                    (
                        att._schedule_dt(local_date, schedule.hour_start_night, tz),
                        att._schedule_dt(
                            local_date - timedelta(days=1),
                            schedule.hour_start_night,
                            tz,
                        ),
                    ),
                    key=lambda dt: abs((att.check_in - dt).total_seconds()),
                )
            else:
                # El domingo no tiene hora de entrada pautada
                if dow == 6:
                    continue

                hour_start = schedule.hour_start

                if dow == 5:
                    # Sin horario de sábado no hay hora de entrada contra la
                    # cual medir: el que viene igual no llega tarde.
                    if not schedule.works_saturday:
                        continue

                    hour_start = schedule._saturday_start()

                start_dt = att._schedule_dt(local_date, hour_start, tz)

            limit = start_dt + timedelta(minutes=schedule.tolerance_minutes or 0)

            att.hours_late = max(
                0.0, (att.check_in - limit).total_seconds()
            ) / 3600.0

    # Depende de todo lo que el cálculo lee, no solo de la salida: el tipo y
    # el turno de la marca -horario y domingo-, el tipo de ingreso -las
    # ausencias se excluyen- y las marcas de salida automática o faltante.
    # Con solo `check_out` y el empleado, cambiar cualquiera de los otros
    # dejaba guardado el resultado viejo.
    @api.depends('check_out', 'employee_id', 'employee_type',
                 'employee_type_shift', 'type_income', 'auto_checkout',
                 'no_checkout')
    def _compute_early_leave(self):
        """Salida anticipada: se fue antes del límite del horario laboral.

        Es el espejo de `_compute_hours_late`, con tres diferencias que
        vienen del propio dato:

        * Las ausencias se guardan como asistencias con entrada = salida a
          la medianoche. Sin excluirlas, cada falta sería una salida
          anticipada de dieciocho horas.
        * El cierre automático del lector escribe una salida fabricada, no
          una que haya marcado alguien: contarla como decisión del empleado
          sería acusarlo de algo que no hizo.
        * El domingo no tiene salida pautada, igual que no tiene entrada.

        El límite en cero apaga el control para ese horario, que es lo que
        deja usar esto solo donde tiene sentido.
        """
        for att in self:
            att.early_leave = False
            att.hours_early_leave = 0.0

            if not (att.check_out and att.employee_id):
                continue

            if att.type_income in self.ABSENCE_INCOME_TYPES:
                continue

            if att.auto_checkout or att.no_checkout:
                continue

            schedule = att._get_work_schedule()

            if not schedule or not schedule.early_leave_limit_hour:
                continue

            tz = att._work_tz()
            local_date = att._to_local(att.check_out, tz).date()

            # El domingo no tiene salida pautada
            if att.employee_type_shift != 'night' and local_date.weekday() == 6:
                continue

            limit_dt = att._schedule_dt(
                local_date, schedule.early_leave_limit_hour, tz)

            faltante = (limit_dt - att.check_out).total_seconds()

            if faltante <= 0:
                continue

            att.early_leave = True
            att.hours_early_leave = faltante / 3600.0

    @api.model_create_multi
    def create(self, vals_list):
        """Marca "Presente Tarde" al registrar la entrada.

        Se hace acá y no con un campo calculado a propósito: `type_income`
        tiene un valor por defecto, y en Odoo un campo calculado editable
        que recibe un valor en el create no ejecuta su cálculo, así que el
        default 'P' lo dejaba siempre en Presente.

        Solo se toca cuando nadie lo mandó explícitamente, para no pisar las
        faltas ni lo que carga el asistente de importación.

        Acá también se toma la foto del tipo y del turno del empleado: son
        los que van a quedar en esta marca para siempre, aunque después la
        persona cambie de turno.
        """
        for vals in vals_list:
            if not vals.get('employee_id'):
                continue

            employee = self.env['hr.employee'].browse(vals['employee_id'])

            # `setdefault` y no asignación directa: el asistente de
            # importación puede traer el turno del archivo, y ese manda.
            vals.setdefault('employee_type', employee.employee_type)
            vals.setdefault('employee_type_shift', employee.type_shift)

            # La API manda el establecimiento del lector que recibió la
            # marca, que es el dato bueno. Sin eso se asume el habitual.
            if not vals.get('work_site_id'):
                vals['work_site_id'] = employee._get_main_work_site().id

        attendances = super().create(vals_list)

        # El tipo que vino explícito manda: así llegan las faltas, las
        # licencias y los permisos, y no hay que pisarlos.
        attendances.browse([
            attendance.id
            for attendance, vals in zip(attendances, vals_list)
            if not vals.get('type_income')
        ])._sync_type_income()

        # La marca real es sagrada: se registra pase lo que pase, sin
        # importar qué permiso o licencia tenga cargado el empleado.
        #
        # Limpiar la ausencia generada de ese día es una prolijidad, no
        # parte del registro, así que va en su propio savepoint: si algo
        # falla ahí, se revierte SOLO esa limpieza y la asistencia queda.
        # Sin el savepoint una excepción acá abortaba toda la transacción
        # -incluida la marca que acababa de llegar del lector-.
        try:
            with self.env.cr.savepoint():
                attendances._drop_generated_absences()
        except Exception:
            _logger.exception(
                'No se pudo quitar la ausencia generada del día para %s. '
                'La marca queda registrada igual: es el dato real.',
                ', '.join(attendances.mapped('employee_id.name')))

        return attendances

    def write(self, vals):
        """Si se corrige la entrada, el tipo de ingreso la sigue.

        `hours_late` es calculado y se rehace solo al cambiar la entrada;
        `type_income` no -es un campo común, por lo que se explica en
        `create`-. Sin esto, corregir una entrada de 9:20 a 9:00 dejaba el
        retraso en cero al lado de un "Presente Tarde", y el reporte de
        RRHH, que cuenta las llegadas tarde por el tipo, la seguía contando.

        Solo reacciona a lo que mueve el retraso (TYPE_INCOME_TRIGGERS), y
        nunca cuando el tipo viene en el mismo write: si alguien lo eligió a
        mano junto con la hora, manda eso.
        """
        res = super().write(vals)

        if ('type_income' not in vals
                and any(campo in vals for campo in TYPE_INCOME_TRIGGERS)):
            self._sync_type_income()

        return res

    def _sync_type_income(self):
        """"Presente" o "Presente Tarde" según el retraso ya calculado.

        Es la única regla del tipo de ingreso de una marca real y la usan
        los tres caminos que la necesitan: el alta, la corrección de la
        entrada y el recálculo manual. Antes estaba copiada en el alta y en
        el recálculo, y la corrección -que no pasaba por ninguno de los dos-
        se quedaba con el tipo viejo.

        Las ausencias (F, L, J) no se tocan: no son marcas, son días sin
        jornada, y su tipo lo decidió quien las cargó.

        Escribe solo las que cambian, en dos tandas y no una por registro.
        Devuelve cuántas cambiaron.
        """
        a_tarde = self.browse()
        a_presente = self.browse()

        for attendance in self:
            if attendance.type_income in ABSENCE_INCOME_TYPES:
                continue

            esperado = 'PT' if (attendance.hours_late or 0.0) > 0.0 else 'P'

            if attendance.type_income == esperado:
                continue

            if esperado == 'PT':
                a_tarde |= attendance
            else:
                a_presente |= attendance

        # Con `type_income` en los vals, estos write no vuelven a disparar
        # la sincronización desde `write`.
        if a_tarde:
            a_tarde.write({'type_income': 'PT'})

        if a_presente:
            a_presente.write({'type_income': 'P'})

        return len(a_tarde) + len(a_presente)

    def _drop_generated_absences(self):
        """La marca real manda: saca la ausencia generada de ese día.

        Una licencia aprobada o un permiso de día completo cargan por
        adelantado el día como ausencia justificada. Si después la persona
        aparece y ficha, esa fila dejó de ser cierta: el día se trabajó.

        La generación ya contempla el orden inverso -no crea nada en un día
        que ya tiene marca-, así que esto cierra la otra mitad y deja un
        solo registro por día venga como venga.

        Solo se borran las generadas (`license_id` o `absence_id`). Una
        falta cargada a mano no se toca: que alguien tenga falta y marca el
        mismo día es justamente lo que RRHH tiene que revisar.
        """
        reales = self.filtered(
            lambda a: a.type_income not in ABSENCE_INCOME_TYPES
            and a.employee_id and a.check_in_date)

        if not reales:
            return

        claves = {(a.employee_id.id, a.check_in_date) for a in reales}

        generadas = self.sudo().search([
            ('employee_id', 'in', reales.mapped('employee_id').ids),
            ('check_in_date', 'in', list({c[1] for c in claves})),
            ('id', 'not in', reales.ids),
            '|',
            ('license_id', '!=', False),
            ('absence_id', '!=', False),
        ]).filtered(
            lambda a: (a.employee_id.id, a.check_in_date) in claves)

        if not generadas:
            return

        _logger.info(
            'Se quitan %s ausencias generadas: llegó la marca real del día '
            '(%s).',
            len(generadas),
            ', '.join(sorted({
                '%s %s' % (a.employee_id.name, a.check_in_date)
                for a in generadas})))

        generadas.unlink()

    @api.model
    def read_group(self, domain, fields, groupby, offset=0, limit=None,
                   orderby=False, lazy=True):
        """Agrupa mostrando el período más reciente arriba.

        Odoo ordena los grupos por el campo de agrupación de forma
        ascendente, así que al agrupar por quincena o por fecha quedaba
        primero el período más viejo. En asistencias interesa lo último,
        igual que el orden de los registros (`_order = check_in desc`).
        """
        groupby_list = [groupby] if isinstance(groupby, str) else list(groupby or [])

        if groupby_list and not orderby:
            first_field = groupby_list[0].split(':')[0]

            if first_field in ('check_in_fortnight', 'check_in', 'check_in_date'):
                orderby = '%s desc' % groupby_list[0]

        return super().read_group(
            domain, fields, groupby,
            offset=offset, limit=limit, orderby=orderby, lazy=lazy,
        )

    @api.constrains('justification')
    def _check_justification_min_words(self):
        for rec in self:
            if rec.create_lector:
                continue
            text = (rec.justification or '').strip()
            # cuenta palabras con letras/números (ignora dobles espacios y signos)
            words = re.findall(r'\w+', text, flags=re.UNICODE)
            if len(words) < 3:
                raise ValidationError(
                    f'La justificación debe tener al menos 3 palabras '
                    f'(actual: {len(words)}).'
                )

    @api.depends('work_site_id', 'employee_id.work_site_id',
                 'employee_id.work_site_ids')
    def _compute_off_site(self):
        """Fichó donde no tiene asignado.

        Se miran los DOS campos de la ficha: el establecimiento principal y
        los establecimientos asignados. Quien tiene Lavalle y Depósito
        asignados trabaja en los dos, así que marcar en cualquiera de ellos
        es normal y no hay nada que señalar; la bandera queda para la marca
        en una sede que la persona no tiene.

        Sin ningún establecimiento cargado no se marca nada: no habría con
        qué comparar y saldrían señaladas todas las marcas.
        """
        for att in self:
            asignados = (
                att.employee_id.work_site_ids | att.employee_id.work_site_id)

            att.off_site = bool(
                att.work_site_id and asignados
                and att.work_site_id not in asignados)

    @api.depends('employee_id', 'check_in_date')
    def _compute_absence_ids(self):
        """Permisos cargados para el empleado y el día de esta marca.

        Se resuelve por (empleado, fecha) y no con una relación guardada
        porque el permiso se puede cargar antes o después de que la persona
        marque, y las dos puntas tienen que encontrarse igual.

        Una sola consulta por lote: se traen los permisos de todos los
        empleados y todas las fechas del recordset y después se cruzan en
        memoria. Ir de a un registro convertía cada listado de asistencias
        en cientos de consultas.
        """
        Absence = self.env['hr.absence'].sudo()

        empleados = self.mapped('employee_id').ids
        fechas = [f for f in set(self.mapped('check_in_date')) if f]

        por_clave = {}

        if empleados and fechas:
            for permiso in Absence.search([
                    ('employee_id', 'in', empleados),
                    ('date', 'in', fechas),
            ]):
                clave = (permiso.employee_id.id, permiso.date)
                por_clave[clave] = por_clave.get(clave, Absence) | permiso

        for att in self:
            permisos = por_clave.get(
                (att.employee_id.id, att.check_in_date), Absence)

            att.absence_ids = permisos
            att.late_justified = any(
                p.absence_type == 'late' for p in permisos)

    # OJO con las dependencias: `absence_ids` es un Many2many calculado, sin
    # almacenar y sin método de búsqueda, así que NO se puede depender de
    # `absence_ids.absence_label`. Para invalidar por ese camino, Odoo tiene
    # que ir del permiso a la asistencia, y la única forma sería buscar sobre
    # `absence_ids`, que no es buscable: al tocar un permiso reventaba.
    #
    # Se depende de lo mismo que `_compute_absence_ids` -empleado y día-,
    # que es lo que determina qué permisos aplican. Como ninguno de los dos
    # campos se almacena, se recalculan en cada lectura igual.
    @api.depends('type_income', 'justification', 'license_id.license_type_id',
                 'license_id.reason', 'license_id.description',
                 'employee_id', 'check_in_date')
    def _compute_absence_reason(self):
        """Una sola columna para leer de un vistazo qué pasó ese día.

        Con licencia se arma con el tipo y el motivo cargados en ella; con
        permiso, con el tipo, el tramo y el motivo; en una falta se muestra
        la justificación. En un día presente completo queda vacío a
        propósito: la columna es para los días que no fueron normales.
        """
        for att in self:
            att.absence_reason = False

            # `sudo`: el motivo se muestra en el listado de asistencias, que
            # ve el supervisor; leer la licencia o el permiso con los
            # permisos del usuario rompería la lista para quien no los tiene
            # a la vista.
            if att.license_id:
                att.absence_reason = att.license_id.sudo()._absence_label()
                continue

            if att.absence_ids:
                att.absence_reason = ' | '.join(
                    att.absence_ids.sudo().mapped('absence_label'))
                continue

            if att.type_income in ('F', 'J'):
                att.absence_reason = (att.justification or '').strip() or False

    # El tipo y el turno de la marca también: el turno decide si la jornada
    # se reparte como de día o de noche, y el tipo elige el horario y el
    # redondeo de los eventuales (ver `_compute_shift_hours`).
    @api.depends('check_in', 'check_out', 'employee_id', 'employee_type',
                 'employee_type_shift')
    def _compute_worked_hours(self):
        for att in self:
            att.worked_hours = 0.0
            att.overtime = 0.0
            att.holiday_hours = 0.0

            if not (att.check_in and att.check_out and att.employee_id):
                continue

            schedule = att._get_work_schedule()

            if not schedule:
                # Sin horario configurado no se puede repartir la jornada.
                # Se deja el tiempo total como horas normales y se avisa en
                # el log: antes esto lanzaba una excepción desde el compute,
                # lo que rompía incluso la lectura de los registros.
                att.worked_hours = max(
                    0.0, (att.check_out - att.check_in).total_seconds()
                ) / 3600.0

                _logger.warning(
                    'Sin horario laboral activo para el tipo "%s" (empleado %s). '
                    'La asistencia %s se calcula sin repartir horas extras.',
                    att.employee_type,
                    att.employee_id.display_name,
                    att.id,
                )
                continue

            att._compute_shift_hours(
                schedule,
                is_eventual=att.employee_type == 'eventual',
            )

    def _compute_shift_hours(self, schedule, is_eventual):
        """Reparte la jornada entre horas normales, al 50% y al 100%.

        La única diferencia real entre fijos y eventuales es que los
        eventuales redondean por tramos de 30 minutos y que el sábado a la
        mañana les cuenta como hora normal, mientras que a los fijos les
        cuenta al 100%.
        """
        self.ensure_one()

        att = self
        tz = att._work_tz()
        day = att._to_local(att.check_in, tz).date()
        dow = day.weekday()
        check_out = att.check_out

        # Regla del negocio: la entrada se trunca a la hora en punto y
        # nunca se cuenta antes del inicio de la jornada.
        ci_floor = att.check_in.replace(minute=0, second=0, microsecond=0)

        # ---------------- Turno noche ----------------
        if att.employee_type_shift == 'night':
            start_dt = att._schedule_dt(day, schedule.hour_start_night, tz)
            end_dt = att._schedule_dt(day, schedule.hour_end_night, tz)

            if end_dt <= start_dt:
                end_dt += timedelta(days=1)

            eff_in = max(ci_floor, start_dt)
            base = att._overlap_seconds(eff_in, check_out, start_dt, end_dt)
            extra = 0.0

            if check_out > end_dt:
                extra = max(0.0, (check_out - max(eff_in, end_dt)).total_seconds())

            if dow in (4, 5):
                # Noche de viernes y de sábado: todo al 100%
                att.holiday_hours = (
                    att._round_hours(base, is_eventual)
                    + att._round_hours(extra, is_eventual)
                )
            else:
                att.worked_hours = att._round_hours(base, is_eventual)
                att.overtime = att._round_hours(extra, is_eventual)
            return

        # ---------------- Domingo o feriado ----------------
        holiday = self.env['hr.holiday.custom'].search([('date', '=', day)], limit=1)

        if dow == 6 or holiday:
            total = max(0.0, (check_out - att.check_in).total_seconds())
            att.holiday_hours = att._round_hours(total, is_eventual)
            return

        # ---------------- Sábado ----------------
        if dow == 5:
            # Sin horario de sábado se paga como un domingo: todo al 100% y
            # desde la hora en que marcó. Es lo que pasa en Lavalle, donde
            # no se trabaja ese día: el que viene no tiene jornada pautada,
            # así que no hay tramo "normal" que descontarle ni una hora de
            # inicio desde la cual empezar a contar.
            if not schedule.works_saturday:
                total = max(0.0, (check_out - att.check_in).total_seconds())
                att.holiday_hours = att._round_hours(total, is_eventual)
                return

            start_dt = att._schedule_dt(day, schedule._saturday_start(), tz)
            sat_end_dt = att._schedule_dt(day, schedule.saturday_end_hour, tz)

            eff_in = max(ci_floor, start_dt)
            base = att._overlap_seconds(eff_in, check_out, start_dt, sat_end_dt)
            after = 0.0

            if check_out > sat_end_dt:
                after = max(
                    0.0, (check_out - max(eff_in, sat_end_dt)).total_seconds()
                )

            if is_eventual:
                # Al eventual la mañana del sábado le cuenta como hora normal
                att.worked_hours = att._round_hours(base, is_eventual)
                att.holiday_hours = att._round_hours(after, is_eventual)
            elif schedule.saturday_as_holiday:
                # Los pocos que tienen el sábado entero al 100%: no se
                # parte la jornada, va todo al mismo lado.
                att.holiday_hours = (
                    att._round_hours(base, is_eventual)
                    + att._round_hours(after, is_eventual)
                )
            else:
                # Los operarios cumplen jornada el sábado: de la hora de
                # inicio a la Hora Fin del sábado son horas trabajadas
                # normales, y recién lo que se hace después va al 50%.
                att.worked_hours = att._round_hours(base, is_eventual)
                att.overtime = att._round_hours(after, is_eventual)
            return

        # ---------------- Lunes a viernes ----------------
        start_dt = att._schedule_dt(day, schedule.hour_start, tz)
        end_dt = att._schedule_dt(day, schedule.hour_end, tz)

        eff_in = max(ci_floor, start_dt)
        base = att._overlap_seconds(eff_in, check_out, start_dt, end_dt)
        extra = 0.0

        if check_out > end_dt:
            extra = max(0.0, (check_out - max(eff_in, end_dt)).total_seconds())

        att.worked_hours = att._round_hours(base, is_eventual)
        att.overtime = att._round_hours(extra, is_eventual)

    # ===================== VALIDACIONES =====================
    @api.constrains('overtime', 'holiday_hours')
    def _check_non_negative_hours(self):
        for att in self:
            if (att.overtime or 0.0) < 0 or (att.holiday_hours or 0.0) < 0:
                raise ValidationError("Las horas extra y las horas de feriado no pueden ser negativas.")

    # ===================== HELPERS =====================
    def _round_hours(self, seconds, is_eventual):
        """Segundos -> horas. Los eventuales redondean por tramos de 30'."""
        if is_eventual:
            return float(self._round_30_up_to_int_hours(seconds))

        return max(0.0, seconds) / 3600.0

    def _round_30_up_to_int_hours(self, seconds):
        """
        Redondeo entero por tramo:
        - <30 min -> 0h
        - >=30 min -> +1h
        - 1h20 -> 1h; 1h31 -> 2h; etc.
        """
        minutes = max(0.0, seconds) / 60.0
        return int((minutes + 30) // 60)

    def _overlap_seconds(self, a_start, a_end, b_start, b_end):
        """Segundos en que se solapan los intervalos [a_start, a_end] y
        [b_start, b_end].

        El inicio del solapamiento es el más TARDÍO de los dos comienzos.
        La versión anterior devolvía siempre `b_start` en las dos ramas del
        if, así que una llegada tarde se liquidaba desde el inicio de la
        jornada como si hubiese llegado a horario.
        """
        if not (a_start and a_end and b_start and b_end):
            return 0.0

        start = max(a_start, b_start)
        end = min(a_end, b_end)

        return max(0.0, (end - start).total_seconds())

    @api.constrains('check_in', 'check_out', 'employee_id')
    def _check_validity(self):
        """Solo controla que las asistencias no se pisen entre sí.

        A diferencia del nativo, NO exige que haya una sola asistencia
        abierta por empleado: en los fijos el cierre automático deja la
        salida vacía a propósito para que RRHH cargue la hora real, así que
        conviven varias abiertas hasta que alguien las completa.
        """
        for attendance in self:
            # Sin entrada no hay tramo que pueda pisarse con otro: es una
            # jornada a la que le falta la hora de llegada, y el control de
            # solapamiento no tiene con qué compararla.
            if not attendance.check_in:
                continue

            # we take the latest attendance before our check_in time and check it doesn't overlap with ours
            last_attendance_before_check_in = self.env['hr.attendance'].search([
                ('employee_id', '=', attendance.employee_id.id),
                ('check_in', '<=', attendance.check_in),
                ('id', '!=', attendance.id),
            ], order='check_in desc', limit=1)
            if last_attendance_before_check_in and last_attendance_before_check_in.check_out and last_attendance_before_check_in.check_out > attendance.check_in:
                # El mensaje nombra la asistencia CON LA QUE CHOCA. El
                # nativo repite acá la hora del registro que se está
                # validando, que es la que la persona ya tiene a la vista y
                # no dice contra qué se está pisando.
                raise exceptions.ValidationError(_(
                    'La asistencia de %(empl_name)s se pisa con otra que ya '
                    'está cargada, del %(desde)s al %(hasta)s. Corregí esa '
                    'antes de cargar esta.',
                    empl_name=attendance.employee_id.name,
                    desde=format_datetime(
                        self.env, last_attendance_before_check_in.check_in,
                        dt_format=False),
                    hasta=format_datetime(
                        self.env, last_attendance_before_check_in.check_out,
                        dt_format=False)))

            if attendance.check_out:
                # we verify that the latest attendance with check_in time before our check_out time
                # is the same as the one before our check_in time computed before, otherwise it overlaps
                last_attendance_before_check_out = self.env['hr.attendance'].search([
                    ('employee_id', '=', attendance.employee_id.id),
                    ('check_in', '<', attendance.check_out),
                    ('id', '!=', attendance.id),
                ], order='check_in desc', limit=1)
                if last_attendance_before_check_out and last_attendance_before_check_in != last_attendance_before_check_out:
                    raise exceptions.ValidationError(_("Cannot create new attendance record for %(empl_name)s, the employee was already checked in on %(datetime)s",
                                                       empl_name=attendance.employee_id.name,
                                                       datetime=format_datetime(self.env, last_attendance_before_check_out.check_in, dt_format=False)))

    # ==================================================================
    # REGISTRO AUTOMÁTICO DE FALTAS
    # ==================================================================
    @api.model
    def _absence_holidays(self, date_from, date_to):
        """Fechas no laborables cargadas dentro del rango.

        Sirve para recorrer un período sin ir a la base día por día: una
        licencia larga son cientos de consultas idénticas.
        """
        return set(self.env['hr.holiday.custom'].sudo().search([
            ('date', '>=', date_from),
            ('date', '<=', date_to),
        ]).mapped('date'))

    @api.model
    def _absence_is_working_day(self, local_date, holidays=None):
        """El día era laborable para la empresa.

        Mismo criterio que usa el cálculo de horas: el domingo y los días
        cargados en Días No Laborales no cuentan. El sábado sí, porque el
        horario laboral tiene su propia hora de entrada y salida.

        `holidays` es el conjunto de fechas ya traído con
        `_absence_holidays`; si no se pasa, se consulta ese solo día.
        """
        if local_date.weekday() == 6:
            return False

        if holidays is not None:
            return local_date not in holidays

        return not self.env['hr.holiday.custom'].sudo().search_count(
            [('date', '=', local_date)])

    @api.model
    def _absence_employees_on_leave(self, employees, local_date):
        """Quiénes tienen una licencia aprobada que cubre ese día."""
        return self.env['hr.license'].sudo().search([
            ('employee_id', 'in', employees.ids),
            ('state', '=', 'approved'),
            ('start_date', '<=', local_date),
            ('end_date', '>=', local_date),
        ]).mapped('employee_id')

    @api.model
    def _absence_employees_with_permit(self, employees, local_date):
        """Quiénes tienen un permiso de día completo para ese día.

        No entran los permisos parciales: esa gente vino, solo que no la
        jornada entera, así que tiene su marca real y no corresponde
        marcarle falta.
        """
        return self.env['hr.absence']._permits_for_day(
            employees, local_date, absence_types=['full_day']
        ).mapped('employee_id')

    @api.model
    def _register_absences_for_day(self, local_date, employee_types=None,
                                   work_site_id=None):
        """Marca como falta a quien no registró ninguna marca ese día.

        Es el motor que usan tanto el cron como el botón manual del
        asistente, así que los dos caminos dejan exactamente el mismo
        resultado.

        Devuelve un resumen —no un número— para que quien lo llama a mano
        pueda explicar por qué no se creó nada: no era día laborable, no
        había ausentes, o estaban todos de licencia.
        """
        resumen = {
            'date': local_date,
            'working_day': True,
            'created': 0,
            'on_leave': 0,
            'marked': 0,
            'total': 0,
        }

        if not self._absence_is_working_day(local_date):
            resumen['working_day'] = False
            _logger.info(
                'Faltas automáticas: %s no es día laborable, no se hace nada.',
                local_date)
            return resumen

        domain = [
            ('state', '=', 'active'),
            ('employee_type', 'in', employee_types or ['employee']),
        ]

        if work_site_id:
            domain.append(('work_site_id', '=', work_site_id))

        employees = self.env['hr.employee'].sudo().search(domain)
        resumen['total'] = len(employees)

        if not employees:
            return resumen

        # Franja del día en UTC, con la zona de la empresa
        tz = pytz.timezone(self.env.company.partner_id.tz or DEFAULT_TZ)
        start = tz.localize(
            datetime.combine(local_date, time.min)
        ).astimezone(pytz.utc).replace(tzinfo=None)
        end = tz.localize(
            datetime.combine(local_date, time.max)
        ).astimezone(pytz.utc).replace(tzinfo=None)

        # Por `check_in_date` y no por un rango sobre `check_in`: es el día
        # local ya calculado, y cubre la jornada que se registró solo con la
        # salida, que tiene la entrada vacía y quedaría fuera del rango.
        con_marca = self.sudo().search([
            ('employee_id', 'in', employees.ids),
            ('check_in_date', '=', local_date),
        ]).mapped('employee_id')

        # Licencia aprobada o permiso de día completo: la ausencia ya está
        # justificada, cargarle una falta encima sería contarla dos veces.
        justificados = (
            self._absence_employees_on_leave(employees, local_date)
            | self._absence_employees_with_permit(employees, local_date)
        ) - con_marca

        ausentes = employees - con_marca - justificados

        resumen['marked'] = len(con_marca)
        resumen['on_leave'] = len(justificados)

        if not ausentes:
            _logger.info(
                'Faltas automáticas del %s: no hubo ausentes.', local_date)
            return resumen

        justificacion = (
            'Falta registrada automáticamente: no hubo ninguna marca el %s.'
            % local_date.strftime('%d/%m/%Y'))

        self.sudo().create([{
            'employee_id': employee.id,
            'check_in': start,
            'check_out': start,
            'type_income': 'F',
            'justification': justificacion,
        } for employee in ausentes])

        resumen['created'] = len(ausentes)

        _logger.info(
            'Faltas automáticas del %s: se registraron %s (%s con licencia '
            'quedaron afuera).',
            local_date, len(ausentes), len(justificados))

        return resumen

    @api.model
    def _cron_register_absences(self, days_ago=1, employee_types=None):
        """Registro automático diario de faltas.

        Se procesa el día ANTERIOR y no el de hoy: el turno noche entra a
        las 22:00 y sale a la mañana siguiente, así que recién al día
        siguiente se sabe con certeza quién no vino.

        Por defecto alcanza solo a los fijos. Un eventual no tiene jornada
        comprometida —se lo convoca cuando hace falta—, así que marcarle
        falta por no venir generaría cientos de registros falsos.
        """
        local_date = fields.Date.subtract(
            fields.Date.context_today(self.env.user), days=days_ago)

        return self._register_absences_for_day(
            local_date, employee_types=employee_types)['created']

    @api.model
    def _migrate_attendance_work_site(self):
        """Completa el establecimiento de las marcas que ya existían.

        Las asistencias anteriores a este campo quedan en NULL, y con eso
        se caerían de los listados por sede, que ahora filtran por él. Se
        les pone el establecimiento habitual del empleado, que es el mejor
        dato disponible hacia atrás.

        Va en SQL y no con el ORM a propósito: es un UPDATE de una sola
        pasada sobre una tabla que puede tener cientos de miles de filas, y
        no dispara ningún cálculo -nada depende de este campo-.

        Es idempotente: solo toca las que están en NULL, así que en las
        actualizaciones siguientes no hace nada.
        """
        self.env.cr.execute("""
            UPDATE hr_attendance a
               SET work_site_id = e.work_site_id
              FROM hr_employee e
             WHERE a.employee_id = e.id
               AND a.work_site_id IS NULL
               AND e.work_site_id IS NOT NULL
        """)

        filas = self.env.cr.rowcount

        if filas:
            self.env['hr.attendance'].invalidate_cache(['work_site_id'])
            _logger.info(
                'Establecimiento de la marca: se completaron %s asistencias '
                'con el establecimiento habitual del empleado.', filas)

        return filas

    def action_recompute_marks(self):
        """Recalcula horas, retraso y tipo de ingreso de las elegidas.

        `worked_hours`, `overtime`, `holiday_hours` y `hours_late` son campos
        calculados ALMACENADOS, y ninguno depende del horario laboral: solo
        de `check_in`, `check_out` y el empleado. O sea que los registros que
        ya existen conservan los valores con los que se guardaron.

        Hay que correr esto después de:
        * asignarle a un empleado un horario laboral distinto del que tenía
          -o de cargarle uno cuando venía usando el horario por defecto-,
        * cambiar las horas o la tolerancia de un horario laboral,
        * corregir la zona horaria.

        Es deliberadamente manual y sobre una selección: recalcular un
        período ya liquidado le cambiaría las horas a algo que ya se pagó.
        """
        registros = self or self.search([])

        # `check_out` además de `check_in`: la salida anticipada depende de
        # la salida, y con solo `check_in` quedaba sin recalcular.
        registros.modified(['check_in', 'check_out'])
        registros.recompute()

        # `type_income` no es calculado. `write` lo rehace cuando se corrige
        # la entrada, pero acá la entrada no cambió -cambió el horario-, así
        # que hay que sincronizarlo con el retraso ya recalculado.
        corregidos = registros._sync_type_income()

        _logger.info(
            'Recalculo de marcas: %s asistencias revisadas, %s corregidas.',
            len(registros), corregidos)

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Recálculo terminado',
                'message': '%s asistencias revisadas, %s cambiaron de tipo '
                           'de ingreso.' % (len(registros), corregidos),
                'type': 'success',
                'sticky': False,
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }

    def action_recompute_early_leave(self):
        """Recalcula solo la salida anticipada de las elegidas.

        Va aparte de `action_recompute_marks` porque responde a otra cosa:
        aquel se corre cuando cambió un horario laboral entero y rehace las
        horas y el tipo de ingreso; este solo relee el límite de salida.

        Hace falta porque `early_leave` es un calculado ALMACENADO que
        depende de `check_out` y del empleado, no del horario: cambiar el
        límite de las 17:45 no toca ni una asistencia de las que ya están.
        Y porque el campo es nuevo: las marcas viejas nacen todas en falso
        hasta que esto pase por encima.
        """
        registros = self or self.search([
            ('check_out', '!=', False),
            ('type_income', 'not in', list(ABSENCE_INCOME_TYPES)),
        ])

        antes = sum(1 for a in registros if a.early_leave)

        registros.modified(['check_out'])
        registros.recompute()

        despues = sum(1 for a in registros if a.early_leave)

        _logger.info(
            'Recalculo de salidas anticipadas: %s asistencias revisadas, '
            'de %s a %s marcadas.', len(registros), antes, despues)

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Salidas anticipadas recalculadas',
                'message': '%s asistencias revisadas. Quedaron %s marcadas '
                           'como salida anticipada (antes eran %s).'
                           % (len(registros), despues, antes),
                'type': 'success',
                'sticky': False,
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }
