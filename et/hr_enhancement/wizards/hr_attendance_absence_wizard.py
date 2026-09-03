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

from datetime import datetime, time

import pytz

from odoo import models, fields, api
from odoo.exceptions import ValidationError

DEFAULT_TZ = 'America/Argentina/Buenos_Aires'


class HrAttendanceAbsenceWizard(models.TransientModel):
    _name = 'hr.attendance.absence.wizard'
    _description = 'Registrar Falta'

    date = fields.Date(
        string='Fecha de la falta', required=True,
        default=fields.Date.context_today)

    employee_type = fields.Selection([
        ('employee', 'Fijos'),
        ('eventual', 'Eventuales'),
        ('all', 'Todos'),
    ], string='Tipo de Empleado', default='employee', required=True)

    work_site_id = fields.Many2one('hr.work.site', string='Establecimiento')

    employee_ids = fields.Many2many(
        'hr.employee', string='Empleados ausentes',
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
        """Quiénes tienen una licencia aprobada que cubre ese día.

        Una licencia aprobada ya genera su propia ausencia justificada, así
        que cargarles además una falta sería contarles dos veces el mismo
        día y, encima, como injustificado.
        """
        return self.env['hr.attendance']._absence_employees_on_leave(
            employees, self.date)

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
            mensaje += (' %s quedaron afuera porque tienen una licencia '
                        'aprobada para esa fecha.' % len(con_licencia))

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
