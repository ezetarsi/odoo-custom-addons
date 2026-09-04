# -*- coding: utf-8 -*-
"""Registro de faltas.

Hasta ahora la única forma de dejar constancia de una falta era importar
una planilla de Excel o editar a mano el campo "Tipo de Ingreso" de un
registro de asistencia. Este asistente lo hace explícito y, sobre todo,
responde la pregunta previa: quiénes no marcaron ese día.

La falta se guarda como una asistencia con `type_income = 'F'` y entrada
igual a la salida, así no suma horas y la liquidación la excluye —que ya
filtra por ese campo— sin tocar nada más del circuito.
"""

from datetime import datetime, time, timedelta

import pytz

from odoo import models, fields, api
from odoo.exceptions import ValidationError

DEFAULT_TZ = 'America/Argentina/Buenos_Aires'

# Tipo elegido en el asistente -> tipos de empleado que procesa el registro
# automático.
EMPLOYEE_TYPES = {
    'employee': ['employee'],
    'eventual': ['eventual'],
    'all': ['employee', 'eventual'],
}

# Tope del registro automático por rango. Es para ponerse al día cuando el
# cron estuvo caído unos días, no para reprocesar el año.
MAX_RANGE_DAYS = 62


class HrAttendanceAbsenceWizard(models.TransientModel):
    _name = 'hr.attendance.absence.wizard'
    _description = 'Registrar Falta'

    date = fields.Date(
        string='Fecha de la falta', required=True,
        default=fields.Date.context_today)

    date_end = fields.Date(
        string='Hasta (opcional)',
        help='Solo para el registro automático: procesa todos los días del '
             'rango. Sirve para ponerse al día si el registro diario estuvo '
             'sin correr. Vacío = solo la fecha de arriba.')

    employee_type = fields.Selection([
        ('employee', 'Fijos'),
        ('eventual', 'Eventuales'),
        ('all', 'Todos'),
    ], string='Tipo de Empleado', default='employee', required=True)

    work_site_id = fields.Many2one('hr.work.site', string='Establecimiento')

    # `domain` en el campo: la búsqueda automática ya filtra por estado,
    # pero al elegirlos a mano el desplegable ofrecía también a los dados
    # de baja, que no tienen jornada que faltar.
    employee_ids = fields.Many2many(
        'hr.employee', string='Empleados ausentes',
        domain="[('state', '!=', 'inactive')]",
        help='Usá "Buscar quién no marcó" para traer automáticamente a los '
             'que no tienen ninguna marca ese día.')

    reason = fields.Text(
        string='Motivo', required=True,
        default='Ausente sin aviso.',
        help='Queda guardado en la justificación de cada registro.')

    absent_count = fields.Integer(
        string='Seleccionados', compute='_compute_absent_count')

    @api.depends('employee_ids')
    def _compute_absent_count(self):
        for wizard in self:
            wizard.absent_count = len(wizard.employee_ids)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _tz(self):
        tz_name = (
            self.env.company.partner_id.tz or self.env.user.tz or DEFAULT_TZ)

        try:
            return pytz.timezone(tz_name)
        except pytz.UnknownTimeZoneError:
            return pytz.timezone(DEFAULT_TZ)

    def _day_bounds_utc(self):
        """Principio y fin del día local, en UTC."""
        tz = self._tz()

        start = tz.localize(datetime.combine(self.date, time.min))
        end = tz.localize(datetime.combine(self.date, time.max))

        return (
            start.astimezone(pytz.utc).replace(tzinfo=None),
            end.astimezone(pytz.utc).replace(tzinfo=None),
        )

    def _absence_moment_utc(self):
        """Momento con el que se graba la falta: medianoche local."""
        tz = self._tz()

        moment = tz.localize(datetime.combine(self.date, time.min))

        return moment.astimezone(pytz.utc).replace(tzinfo=None)

    def _employee_domain(self):
        domain = [('state', '=', 'active')]

        if self.employee_type != 'all':
            domain.append(('employee_type', '=', self.employee_type))

        if self.work_site_id:
            domain.append(('work_site_id', '=', self.work_site_id.id))

        return domain

    def _employees_with_attendance(self, employees):
        """Quiénes ya tienen una marca ese día."""
        start, end = self._day_bounds_utc()

        return self.env['hr.attendance'].search([
            ('employee_id', 'in', employees.ids),
            ('check_in', '>=', start),
            ('check_in', '<=', end),
        ]).mapped('employee_id')

    def _employees_on_leave(self, employees):
        """Quiénes tienen la ausencia de ese día ya justificada.

        Una licencia aprobada o un permiso de día completo generan su
        propia ausencia justificada, así que cargarles además una falta
        sería contarles dos veces el mismo día y, encima, como
        injustificado.
        """
        Attendance = self.env['hr.attendance']

        return (
            Attendance._absence_employees_on_leave(employees, self.date)
            | Attendance._absence_employees_with_permit(employees, self.date)
        )

    # ------------------------------------------------------------------
    # Acciones
    # ------------------------------------------------------------------
    def action_load_absent(self):
        """Trae a los que no registraron ninguna marca ese día.

        Los que están de licencia aprobada quedan afuera: su día ya está
        justificado y no corresponde marcarles falta.
        """
        self.ensure_one()

        employees = self.env['hr.employee'].search(self._employee_domain())
        presentes = self._employees_with_attendance(employees)
        con_licencia = self._employees_on_leave(employees)

        self.employee_ids = employees - presentes - con_licencia

        return {
            'type': 'ir.actions.act_window',
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'new',
        }

    def action_register_automatic(self):
        """Corre el registro automático de faltas a pedido.

        Es el mismo motor que la acción planificada diaria, así que el
        resultado es idéntico: solo días laborables, se saltea al que marcó
        y al que tiene licencia aprobada. Está para poder cerrar el día sin
        depender de que el cron haya corrido.
        """
        self.ensure_one()

        hoy = fields.Date.context_today(self)
        desde = self.date
        hasta = self.date_end or self.date

        if desde > hoy:
            raise ValidationError(
                'No se puede registrar una falta con fecha futura.')

        if hasta < desde:
            raise ValidationError(
                'La fecha "Hasta" no puede ser anterior a la fecha de la '
                'falta.')

        # El día de hoy todavía no terminó: el turno noche entra 22:00 y
        # sale a la mañana siguiente, así que marcarle falta ahora sería
        # adelantarse. Es el mismo criterio del registro diario.
        if hasta >= hoy:
            hasta = hoy - timedelta(days=1)

        if hasta < desde:
            raise ValidationError(
                'El registro automático procesa hasta el día de ayer: recién '
                'entonces se sabe con certeza quién no vino. Para cargar una '
                'falta de hoy usá "Buscar quién no marcó".')

        if (hasta - desde).days + 1 > MAX_RANGE_DAYS:
            raise ValidationError(
                'El rango no puede superar los %s días.' % MAX_RANGE_DAYS)

        Attendance = self.env['hr.attendance']
        tipos = EMPLOYEE_TYPES[self.employee_type]

        creadas = con_licencia = no_laborables = 0
        dia = desde

        while dia <= hasta:
            resumen = Attendance._register_absences_for_day(
                dia,
                employee_types=tipos,
                work_site_id=self.work_site_id.id or None)

            if resumen['working_day']:
                creadas += resumen['created']
                con_licencia += resumen['on_leave']
            else:
                no_laborables += 1

            dia += timedelta(days=1)

        periodo = desde.strftime('%d/%m/%Y')

        if hasta != desde:
            periodo += ' al %s' % hasta.strftime('%d/%m/%Y')

        mensaje = 'Se registraron %s faltas del %s.' % (creadas, periodo)

        if con_licencia:
            mensaje += (' %s quedaron afuera por tener una licencia aprobada.'
                        % con_licencia)

        if no_laborables:
            mensaje += (' %s días del rango eran domingo o feriado y no se '
                        'procesaron.' % no_laborables)

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Registro automático de faltas',
                'message': mensaje,
                'type': 'success' if creadas else 'warning',
                'sticky': False,
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }

    def action_confirm(self):
        self.ensure_one()

        if not self.employee_ids:
            raise ValidationError(
                'No hay ningún empleado seleccionado. Usá "Buscar quién no '
                'marcó" o elegilos a mano.')

        if self.date > fields.Date.context_today(self):
            raise ValidationError(
                'No se puede registrar una falta con fecha futura.')

        Attendance = self.env['hr.attendance']

        # Se saltea a quien ya tenga una marca ese día: evita duplicar la
        # falta si se corre el asistente dos veces. Y a quien esté de
        # licencia aprobada, aunque lo hayan agregado a mano: esa ausencia
        # ya está justificada.
        ya_tienen = self._employees_with_attendance(self.employee_ids)
        con_licencia = self._employees_on_leave(self.employee_ids) - ya_tienen
        pendientes = self.employee_ids - ya_tienen - con_licencia

        if not pendientes:
            raise ValidationError(
                'No quedó ningún empleado para registrar: todos los '
                'seleccionados ya tienen un registro para esa fecha o están '
                'de licencia aprobada.')

        moment = self._absence_moment_utc()

        justificacion = 'Falta registrada por %s. %s' % (
            self.env.user.name, (self.reason or '').strip())

        creados = Attendance
        for employee in pendientes:
            creados |= Attendance.create({
                'employee_id': employee.id,
                'check_in': moment,
                'check_out': moment,
                'type_income': 'F',
                'justification': justificacion,
            })

        mensaje = 'Se registraron %s faltas del %s.' % (
            len(creados), self.date.strftime('%d/%m/%Y'))

        if ya_tienen:
            mensaje += (' %s empleados quedaron afuera porque ya tenían una '
                        'marca ese día.' % len(ya_tienen))

        if con_licencia:
            mensaje += (' %s quedaron afuera porque ya tienen la ausencia '
                        'justificada (licencia o permiso).' % len(con_licencia))

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Faltas registradas',
                'message': mensaje,
                'type': 'success',
                'sticky': False,
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }
