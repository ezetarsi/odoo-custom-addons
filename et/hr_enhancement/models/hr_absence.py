# -*- coding: utf-8 -*-
"""Permisos y ausencias parciales.

Es el hueco que quedaba entre la falta y la licencia:

* **Falta** -`type_income='F'`-: no vino y no está justificado.
* **Licencia** -`hr.license`-: no vino durante un período, con respaldo
  formal y circuito de aprobación.
* **Permiso** -este modelo-: vino pero no la jornada completa, o faltó un
  día suelto avisando y sin certificado.

A diferencia de la licencia, el permiso NO tiene circuito de aprobación:
lo carga RR.HH. y queda vigente en el momento. Por eso lleva chatter con
seguimiento de los campos clave: sin aprobador, el historial de cambios
es la única trazabilidad de quién autorizó qué.

Los tramos parciales no crean una asistencia: anotan la que ya existe,
porque la persona efectivamente marcó. El día completo justificado sí la
crea -con `type_income='J'`-, igual que hace la licencia, para que el día
no quede como un hueco en el panel ni se lo pise el registro de faltas.
"""

import logging

from datetime import datetime, time

from odoo import models, fields, api
from odoo.exceptions import ValidationError, UserError

_logger = logging.getLogger(__name__)

# Mismos grupos que licencias: un permiso es una decisión de RR.HH.
ABSENCE_MANAGER_GROUPS = (
    'hr_enhancement.group_hr_supervisor',
    'hr_enhancement.group_hr_administrador',
)

# Cada tipo pide lo mínimo para entenderlo, y nada más:
#
# * llegada tarde -> cuánto tardó, en horas y minutos. Lo que importa es
#   el tamaño de la demora, no a qué hora exacta llegó: eso ya queda en
#   la marca de entrada.
# * salida anticipada -> a qué hora se va. Se carga la hora PREVISTA, y
#   después el lector registra la real: teniendo las dos se ve si se fue
#   cuando dijo. Cuánto se fue antes se calcula solo contra su horario.
# * salida y regreso -> el tramo exacto en que no estuvo, porque es el
#   único caso donde importa en qué momento del día fue.
# * día completo -> ni horario ni cantidad: alcanza con la fecha y el
#   motivo.
TYPES_WITH_RANGE = ('partial',)
TYPES_WITH_DURATION = ('late',)
TYPES_WITH_EXIT_HOUR = ('early_leave',)

# Campos que obligan a rehacer la asistencia generada del día completo.
SYNC_TRIGGER_FIELDS = {'employee_id', 'date', 'absence_type', 'reason'}


class HrAbsence(models.Model):
    _name = 'hr.absence'
    _inherit = ['mail.thread']
    _description = 'Permiso / Ausencia parcial'
    _order = 'date desc, id desc'
    _rec_name = 'employee_id'

    # El dominio deja fuera a los dados de baja: la baja no archiva al
    # empleado, solo le cambia el estado, así que sin esto el desplegable
    # los seguía ofreciendo. Los permisos ya cargados de alguien que
    # después se fue se siguen viendo: el dominio filtra la búsqueda, no
    # los valores guardados.
    employee_id = fields.Many2one(
        'hr.employee', string='Empleado', required=True, index=True,
        domain="[('state', '!=', 'inactive')]", tracking=True)
    date = fields.Date(
        string='Fecha', required=True, index=True,
        default=fields.Date.context_today, tracking=True)

    absence_type = fields.Selection(
        selection=[
            ('late', 'Llegada tarde justificada'),
            ('early_leave', 'Salida anticipada'),
            ('partial', 'Salida y regreso'),
            ('full_day', 'Día completo justificado'),
        ],
        string='Tipo', required=True, default='late', index=True,
        tracking=True,
        help='Llegada tarde: vino después de hora con motivo autorizado, y '
             'no se le cuenta como llegada tarde. Se carga cuánto tardó.\n'
             'Salida anticipada: se fue antes de terminar la jornada. Se '
             'carga a qué hora se va; la real la registra el lector.\n'
             'Salida y regreso: se ausentó un rato en el medio y volvió. Es '
             'el único que lleva el tramo horario.\n'
             'Día completo: faltó todo el día avisando, sin que corresponda '
             'una licencia formal.')

    permit_hours = fields.Float(
        string='Tiempo de tardanza', tracking=True,
        help='Cuánto va a tardar, en horas y minutos: 1:30 es una hora y '
             'media. Se compara contra la entrada real del lector.')

    exit_hour = fields.Float(
        string='Hora de salida prevista', tracking=True,
        help='A qué hora se va, en formato 24h: 15.5 es 15:30. La salida '
             'real la registra el lector, y las dos quedan a la vista para '
             'comparar.')

    # Solo en "salida y regreso": es el tramo en el que NO estuvo. En los
    # demás tipos el momento del día no aporta nada.
    time_from = fields.Float(
        string='Desde', tracking=True,
        help='Formato 24h: 12.5 = 12:30. Es el inicio del tramo ausente.')
    time_to = fields.Float(
        string='Hasta', tracking=True,
        help='Formato 24h: 14.25 = 14:15. Es el fin del tramo ausente.')
    hours = fields.Float(
        string='Horas ausente', compute='_compute_hours', store=True,
        help='El tiempo del permiso, o la duración del tramo en la salida y '
             'regreso. En el día completo queda en cero: ahí no se registra '
             'cantidad.')

    # ------------------------------------------------------------------
    # Referencia del día: qué tenía pautado y qué marcó en realidad.
    #
    # Es lo que permite ver de una que el permiso no se corresponde con lo
    # que pasó -por ejemplo, un permiso de llegada tarde para alguien que
    # terminó marcando temprano-.
    # ------------------------------------------------------------------
    schedule_start = fields.Float(
        string='Entrada pautada', compute='_compute_day_reference',
        help='Hora de entrada del horario laboral del empleado para esa '
             'fecha, contemplando turno noche y sábado.')
    schedule_end = fields.Float(
        string='Salida pautada', compute='_compute_day_reference')
    attendance_check_in = fields.Datetime(
        string='Entrada registrada', compute='_compute_day_reference',
        help='La marca real de ese día, si ya existe.')
    attendance_check_out = fields.Datetime(
        string='Salida registrada', compute='_compute_day_reference')

    expected_hour = fields.Float(
        string='Hora prevista', compute='_compute_day_reference',
        help='La hora que implica el permiso: en la llegada tarde, la '
             'entrada pautada más el tiempo declarado; en la salida '
             'anticipada, la hora de salida cargada.')
    real_hour = fields.Float(
        string='Hora real', compute='_compute_day_reference',
        help='La hora que registró el lector: la entrada en la llegada '
             'tarde, la salida en la salida anticipada.')
    hour_difference = fields.Float(
        string='Diferencia', compute='_compute_day_reference',
        help='Real menos prevista. Negativo significa que llegó o se fue '
             'antes de lo declarado.')

    mark_contradicts = fields.Boolean(
        string='La marca no coincide', compute='_compute_day_reference',
        help='La marca real desmiente el permiso: llegó a horario -o '
             'antes- teniendo un permiso de llegada tarde, o se fue a '
             'horario teniendo uno de salida anticipada.')

    reason = fields.Char(
        string='Motivo', required=True, tracking=True,
        help='Se muestra en el panel de asistencias y al lado del nombre, '
             'así que conviene una línea corta y clara.')

    # Se completan solos desde el empleado. Van almacenados porque el
    # listado agrupa por ellos, y agrupar no funciona sobre un related
    # sin `store`.
    work_site_id = fields.Many2one(
        related='employee_id.work_site_id', string='Establecimiento',
        store=True, readonly=True)
    work_area_id = fields.Many2one(
        related='employee_id.work_area_id', string='Área',
        store=True, readonly=True)

    # Solo para el día completo: la asistencia que generó este permiso, del
    # mismo modo que lo hace una licencia aprobada. Los tipos parciales no
    # generan nada, anotan la marca real (ver `hr.attendance.absence_ids`).
    attendance_ids = fields.One2many(
        'hr.attendance', 'absence_id', string='Asistencia generada')

    absence_label = fields.Char(
        string='Detalle', compute='_compute_absence_label',
        help='Tipo, tramo y motivo en una línea.')

    # ------------------------------------------------------------------
    # Permisos de uso
    # ------------------------------------------------------------------
    @api.model
    def _is_absence_manager(self):
        return self.env.su or any(
            self.env.user.has_group(group)
            for group in ABSENCE_MANAGER_GROUPS
        )

    def _check_can_manage(self):
        """Cargar un permiso es potestad de Supervisor/Administrador.

        No hay circuito de aprobación, así que el control de quién puede
        crearlo es el único que hay. Los `attrs` de la vista y el ACL son
        la primera barrera; esto cierra la puerta del RPC.
        """
        if not self._is_absence_manager():
            raise UserError(
                'Solo un Supervisor o un Administrador de RR.HH. puede '
                'cargar un permiso. Si necesitás uno, pedilo a RR.HH.'
            )

    # ------------------------------------------------------------------
    # Cálculos
    # ------------------------------------------------------------------
    def _schedule_bounds(self):
        """Entrada y salida pautadas del empleado para esa fecha.

        Contempla turno noche y sábado con el mismo criterio que el cálculo
        de asistencias, y cae al horario por defecto del tipo cuando la
        ficha no tiene uno propio.
        """
        self.ensure_one()

        if not (self.employee_id and self.date):
            return 0.0, 0.0

        schedule = self.employee_id.work_schedule_id

        if not schedule:
            schedule = self.env['hr.work.schedule'].sudo()._get_default_for_type(
                self.employee_id.employee_type)

        if not schedule:
            return 0.0, 0.0

        if self.employee_id.type_shift == 'night':
            return schedule.hour_start_night, schedule.hour_end_night

        if self.date.weekday() == 5:
            return (
                (schedule.hour_start or 0.0)
                + (schedule.saturday_start_delay or 0.0),
                schedule.saturday_end_hour,
            )

        return schedule.hour_start, schedule.hour_end

    @api.depends('absence_type', 'permit_hours', 'exit_hour', 'time_from',
                 'time_to', 'employee_id', 'date')
    def _compute_hours(self):
        for record in self:
            if record.absence_type in TYPES_WITH_DURATION:
                record.hours = max(0.0, record.permit_hours or 0.0)

            elif record.absence_type in TYPES_WITH_EXIT_HOUR:
                # Cuánto se fue antes NO se tipea: sale de restar la hora
                # de salida a la pautada de ese día.
                _inicio, fin = record._schedule_bounds()

                record.hours = max(0.0, (fin or 0.0) - (record.exit_hour or 0.0))

            elif record.absence_type in TYPES_WITH_RANGE:
                record.hours = max(
                    0.0, (record.time_to or 0.0) - (record.time_from or 0.0))

            else:
                record.hours = 0.0

    @api.depends('absence_type', 'permit_hours', 'exit_hour', 'time_from',
                 'time_to', 'reason')
    def _compute_absence_label(self):
        etiquetas = dict(self._fields['absence_type']._description_selection(
            self.env))

        for record in self:
            partes = [etiquetas.get(record.absence_type, 'Permiso')]

            if record.absence_type in TYPES_WITH_DURATION and record.permit_hours:
                partes.append('%s h' % record._format_hour(record.permit_hours))
            elif record.absence_type in TYPES_WITH_EXIT_HOUR and record.exit_hour:
                partes.append('sale %s' % record._format_hour(record.exit_hour))
            elif record.absence_type in TYPES_WITH_RANGE and record.hours:
                partes.append('%s a %s' % (
                    record._format_hour(record.time_from),
                    record._format_hour(record.time_to)))

            if (record.reason or '').strip():
                partes.append(record.reason.strip())

            record.absence_label = ' · '.join(partes)

    @api.depends('employee_id', 'date', 'absence_type', 'permit_hours',
                 'exit_hour')
    def _compute_day_reference(self):
        """Lo declarado en el permiso contra lo que registró el lector.

        El permiso se carga por lo que la persona AVISÓ, y lo que después
        pasa puede ser otra cosa: avisa que llega dos horas tarde y termina
        llegando temprano. Poner las dos horas una al lado de la otra es lo
        que permite darse cuenta sin salir del permiso.

        La hora prevista se deriva, no se tipea: en la llegada tarde es la
        entrada pautada más el tiempo declarado; en la salida anticipada es
        directamente la hora cargada.
        """
        Attendance = self.env['hr.attendance'].sudo()

        for record in self:
            record.schedule_start, record.schedule_end = \
                record._schedule_bounds()

            record.attendance_check_in = False
            record.attendance_check_out = False
            record.expected_hour = 0.0
            record.real_hour = 0.0
            record.hour_difference = 0.0
            record.mark_contradicts = False

            if record.absence_type == 'late':
                record.expected_hour = (
                    (record.schedule_start or 0.0) + (record.permit_hours or 0.0))
            elif record.absence_type == 'early_leave':
                record.expected_hour = record.exit_hour or 0.0

            if not (record.employee_id and record.date):
                continue

            marca = Attendance.search([
                ('employee_id', '=', record.employee_id.id),
                ('check_in_date', '=', record.date),
                ('type_income', 'not in', Attendance.ABSENCE_INCOME_TYPES),
            ], order='id asc', limit=1)

            if not marca:
                continue

            record.attendance_check_in = marca.check_in
            record.attendance_check_out = marca.check_out

            # Se compara la punta que le corresponde a cada tipo: la
            # entrada en la llegada tarde, la salida en la anticipada.
            if record.absence_type == 'late' and marca.check_in:
                record.real_hour = record._local_hour(marca, marca.check_in)

                # Llegó a horario o antes: el permiso no se usó.
                record.mark_contradicts = bool(
                    record.schedule_start
                    and record.real_hour <= record.schedule_start)

            elif record.absence_type == 'early_leave' and marca.check_out:
                record.real_hour = record._local_hour(marca, marca.check_out)

                # Se fue a horario o después: no hubo salida anticipada.
                record.mark_contradicts = bool(
                    record.schedule_end
                    and record.real_hour >= record.schedule_end)

            if record.expected_hour and record.real_hour:
                record.hour_difference = (
                    record.real_hour - record.expected_hour)

    @staticmethod
    def _local_hour(attendance, moment):
        """Datetime UTC de una marca -> hora local como float (8.5 = 08:30)."""
        local = attendance._to_local(moment, attendance._work_tz())

        return local.hour + local.minute / 60.0 + local.second / 3600.0

    @staticmethod
    def _format_hour(value):
        """0.0-24.0 -> 'HH:MM'."""
        total = int(round((value or 0.0) * 60))

        return '%02d:%02d' % (total // 60, total % 60)

    @api.depends('employee_id', 'date')
    def _compute_display_name(self):
        # Odoo 19: `name_get` ya no existe, el nombre visible se calcula acá.
        for record in self:
            record.display_name = '%s · %s' % (
                record.employee_id.name or '',
                record.date.strftime('%d/%m/%Y') if record.date else '')

    # ------------------------------------------------------------------
    # Validaciones
    # ------------------------------------------------------------------
    @api.constrains('absence_type', 'permit_hours', 'exit_hour', 'time_from',
                    'time_to')
    def _check_hours(self):
        for record in self:
            if record.absence_type in TYPES_WITH_DURATION:
                if record.permit_hours <= 0:
                    raise ValidationError(
                        'Indicá cuánto va a tardar, en horas y minutos '
                        '(1:30 es una hora y media).')

                if record.permit_hours > 24.0:
                    raise ValidationError(
                        'La tardanza no puede superar las 24 horas. Para un '
                        'día entero usá "Día completo justificado".')
                continue

            if record.absence_type in TYPES_WITH_EXIT_HOUR:
                if not 0.0 < record.exit_hour <= 24.0:
                    raise ValidationError(
                        'Indicá a qué hora se va, en formato 24h '
                        '(15.5 = 15:30).')
                continue

            if record.absence_type not in TYPES_WITH_RANGE:
                # El día completo no lleva horario ni cantidad.
                continue

            if not record.time_to:
                raise ValidationError(
                    'Indicá el tramo en el que la persona no estuvo '
                    '(Desde y Hasta).')

            if record.time_to <= record.time_from:
                raise ValidationError(
                    'La hora "Hasta" tiene que ser posterior a "Desde".')

            for valor in (record.time_from, record.time_to):
                if not 0.0 <= valor <= 24.0:
                    raise ValidationError(
                        'Las horas se cargan en formato 24h, entre 0 y 24 '
                        '(12.5 = 12:30).')

    @api.constrains('employee_id', 'date', 'absence_type')
    def _check_no_duplicate_full_day(self):
        """Un solo permiso de día completo por persona y fecha.

        Los parciales sí se pueden repetir -alguien puede llegar tarde y
        además irse antes-, pero dos días completos sobre la misma fecha
        son el mismo hecho cargado dos veces.
        """
        for record in self:
            if record.absence_type != 'full_day':
                continue

            if self.search_count([
                    ('id', '!=', record.id),
                    ('employee_id', '=', record.employee_id.id),
                    ('date', '=', record.date),
                    ('absence_type', '=', 'full_day'),
            ]):
                raise ValidationError(
                    '%s ya tiene un permiso de día completo cargado para el '
                    '%s.' % (record.employee_id.name,
                             record.date.strftime('%d/%m/%Y')))

    # ------------------------------------------------------------------
    # Onchange
    # ------------------------------------------------------------------
    @api.onchange('absence_type')
    def _onchange_absence_type(self):
        """Limpia lo que el tipo elegido ya no usa.

        Sin esto, cambiar de "salida y regreso" a "salida anticipada"
        dejaba el tramo cargado en la base aunque el formulario no lo
        muestre, y después aparecía en la etiqueta y en el total de horas.
        """
        for record in self:
            if record.absence_type not in TYPES_WITH_DURATION:
                record.permit_hours = 0.0

            if record.absence_type not in TYPES_WITH_EXIT_HOUR:
                record.exit_hour = 0.0

            if record.absence_type not in TYPES_WITH_RANGE:
                record.time_from = 0.0
                record.time_to = 0.0

    # ------------------------------------------------------------------
    # Sincronización con asistencias
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        self._check_can_manage()

        absences = super().create(vals_list)
        absences._sync_attendance()

        return absences

    def write(self, vals):
        self._check_can_manage()

        res = super().write(vals)

        if SYNC_TRIGGER_FIELDS & set(vals):
            self._sync_attendance()

        return res

    def unlink(self):
        self._check_can_manage()

        # Las asistencias generadas se van solas por el `ondelete='cascade'`
        # del campo, pero las que eran una falta antes tienen que volver a
        # serlo en vez de desaparecer.
        self._remove_generated_attendance()

        return super().unlink()

    def _attendance_justification(self):
        """Texto de la asistencia generada. Mínimo 3 palabras."""
        self.ensure_one()

        return 'Ausencia justificada: %s' % (self.reason or 'sin motivo')

    def _remove_generated_attendance(self):
        """Deshace la asistencia que generó el permiso de día completo."""
        if not self.ids:
            return

        generadas = self.env['hr.attendance'].sudo().search(
            [('absence_id', 'in', self.ids)])

        convertidas = generadas.filtered('was_unjustified')
        creadas = generadas - convertidas

        convertidas.write({
            'type_income': 'F',
            'absence_id': False,
            'was_unjustified': False,
        })
        creadas.unlink()

    def _sync_attendance(self):
        """Deja la asistencia del día en línea con el permiso.

        Solo actúa sobre el día completo. Los parciales no generan nada:
        la persona marcó, y su permiso se lee desde la marca real a través
        de `hr.attendance.absence_ids`.
        """
        Attendance = self.env['hr.attendance'].sudo()

        for record in self:
            record._remove_generated_attendance()

            if record.absence_type != 'full_day' or not record.employee_id:
                continue

            if not Attendance._absence_is_working_day(record.date):
                continue

            existentes = Attendance.search([
                ('employee_id', '=', record.employee_id.id),
                ('check_in_date', '=', record.date),
            ])

            if existentes:
                # El certificado interno llega después de que el registro
                # diario ya cargó la falta: se convierte en día justificado.
                # Si además hay una marca real, la persona vino y manda esa.
                faltas = existentes.filtered(lambda a: a.type_income == 'F')

                if faltas and faltas == existentes:
                    faltas.write({
                        'type_income': 'J',
                        'absence_id': record.id,
                        'was_unjustified': True,
                    })

                continue

            tz = Attendance._work_tz()
            momento = Attendance._local_to_utc(
                datetime.combine(record.date, time.min), tz)

            Attendance.create({
                'employee_id': record.employee_id.id,
                'check_in': momento,
                'check_out': momento,
                'type_income': 'J',
                'absence_id': record.id,
                'justification': record._attendance_justification(),
            })

            _logger.info(
                'Permiso %s (%s, %s): día completo justificado.',
                record.id, record.employee_id.name, record.date)

    # ------------------------------------------------------------------
    # Consultas que usan el panel y el registro de faltas
    # ------------------------------------------------------------------
    @api.model
    def _permits_for_day(self, employees, local_date, absence_types=None):
        """Permisos de esas personas para ese día."""
        domain = [
            ('employee_id', 'in', employees.ids),
            ('date', '=', local_date),
        ]

        if absence_types:
            domain.append(('absence_type', 'in', list(absence_types)))

        return self.sudo().search(domain)
