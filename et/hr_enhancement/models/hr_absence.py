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

# Tipos que ocupan solo un tramo del día. En todos ellos "desde/hasta" es
# el rango en el que la persona NO estuvo.
PARTIAL_TYPES = ('late', 'early_leave', 'partial')

# Campos que obligan a rehacer la asistencia generada del día completo.
SYNC_TRIGGER_FIELDS = {'employee_id', 'date', 'absence_type', 'reason'}


class HrAbsence(models.Model):
    _name = 'hr.absence'
    _inherit = ['mail.thread']
    _description = 'Permiso / Ausencia parcial'
    _order = 'date desc, id desc'
    _rec_name = 'employee_id'

    employee_id = fields.Many2one(
        'hr.employee', string='Empleado', required=True, index=True,
        tracking=True)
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
             'no se le cuenta como llegada tarde.\n'
             'Salida anticipada: se fue antes de terminar la jornada.\n'
             'Salida y regreso: se ausentó un rato en el medio y volvió.\n'
             'Día completo: faltó todo el día avisando, sin que corresponda '
             'una licencia formal.')

    # En los tres tipos parciales el rango es el tramo que la persona NO
    # estuvo: llegó 10:00 cuando entraba 08:00 -> de 08:00 a 10:00.
    time_from = fields.Float(
        string='Desde', tracking=True,
        help='Formato 24h: 8.5 = 08:30. Es el inicio del tramo ausente.')
    time_to = fields.Float(
        string='Hasta', tracking=True,
        help='Formato 24h: 10.25 = 10:15. Es el fin del tramo ausente.')
    hours = fields.Float(
        string='Horas ausente', compute='_compute_hours', store=True,
        help='Duración del tramo. En el día completo queda en cero: las '
             'horas del día salen del horario laboral, no de acá.')

    reason = fields.Char(
        string='Motivo', required=True, tracking=True,
        help='Se muestra en el panel de asistencias y al lado del nombre, '
             'así que conviene una línea corta y clara.')
    paid = fields.Boolean(
        string='Con goce de sueldo', default=True, tracking=True,
        help='Sin marcar, el tramo se considera no remunerado. Es '
             'informativo: las horas trabajadas salen igual de las marcas.')

    document = fields.Binary(string='Comprobante')
    document_name = fields.Char(string='Nombre del comprobante')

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
    @api.depends('absence_type', 'time_from', 'time_to')
    def _compute_hours(self):
        for record in self:
            if record.absence_type == 'full_day':
                record.hours = 0.0
                continue

            record.hours = max(
                0.0, (record.time_to or 0.0) - (record.time_from or 0.0))

    @api.depends('absence_type', 'time_from', 'time_to', 'reason')
    def _compute_absence_label(self):
        etiquetas = dict(self._fields['absence_type']._description_selection(
            self.env))

        for record in self:
            partes = [etiquetas.get(record.absence_type, 'Permiso')]

            if record.absence_type in PARTIAL_TYPES and record.hours:
                partes.append('%s a %s' % (
                    record._format_hour(record.time_from),
                    record._format_hour(record.time_to)))

            if (record.reason or '').strip():
                partes.append(record.reason.strip())

            record.absence_label = ' · '.join(partes)

    @staticmethod
    def _format_hour(value):
        """0.0-24.0 -> 'HH:MM'."""
        total = int(round((value or 0.0) * 60))

        return '%02d:%02d' % (total // 60, total % 60)

    def name_get(self):
        return [
            (record.id, '%s · %s' % (
                record.employee_id.name or '',
                record.date.strftime('%d/%m/%Y') if record.date else ''))
            for record in self
        ]

    # ------------------------------------------------------------------
    # Validaciones
    # ------------------------------------------------------------------
    @api.constrains('absence_type', 'time_from', 'time_to')
    def _check_hours(self):
        for record in self:
            if record.absence_type == 'full_day':
                continue

            if not record.time_to:
                raise ValidationError(
                    'Indicá el tramo en el que la persona no estuvo '
                    '(Desde y Hasta). Solo el día completo va sin horario.')

            if record.time_to <= record.time_from:
                raise ValidationError(
                    'La hora "Hasta" tiene que ser posterior a "Desde".')

            for valor in (record.time_from, record.time_to):
                if not 0.0 <= valor <= 24.0:
                    raise ValidationError(
                        'Las horas se cargan en formato 24h, entre 0 y 24 '
                        '(8.5 = 08:30).')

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
    @api.onchange('employee_id', 'absence_type')
    def _onchange_propose_hours(self):
        """Propone el tramo a partir del horario laboral del empleado.

        Es solo una sugerencia para no tipear: RR.HH. la corrige con la
        hora real. Sin horario cargado no propone nada.
        """
        for record in self:
            if record.absence_type not in PARTIAL_TYPES or not record.employee_id:
                continue

            schedule = record.employee_id.work_schedule_id

            if not schedule:
                continue

            if record.absence_type == 'late' and not record.time_from:
                record.time_from = schedule.hour_start
            elif record.absence_type == 'early_leave' and not record.time_to:
                record.time_to = schedule.hour_end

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
