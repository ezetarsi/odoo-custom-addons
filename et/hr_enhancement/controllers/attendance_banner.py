# -*- coding: utf-8 -*-
"""Resumen del día arriba de los listados de asistencia.

Usa `banner_route`, el mecanismo nativo de Odoo: la vista declara una ruta
y el cliente inserta el HTML que devuelve encima de la lista o el kanban.
Sale más barato y más estable que un componente propio, y funciona igual
en las dos vistas sin duplicar nada.
"""

from datetime import datetime, time

import pytz

from odoo import http, fields
from odoo.http import request

DEFAULT_TZ = 'America/Argentina/Buenos_Aires'


class AttendanceBanner(http.Controller):

    def _tz(self):
        tz_name = (
            request.env.company.partner_id.tz
            or request.env.user.tz
            or DEFAULT_TZ
        )

        try:
            return pytz.timezone(tz_name)
        except pytz.UnknownTimeZoneError:
            return pytz.timezone(DEFAULT_TZ)

    def _today_bounds_utc(self):
        tz = self._tz()
        today = fields.Date.context_today(request.env.user)

        start = tz.localize(datetime.combine(today, time.min))
        end = tz.localize(datetime.combine(today, time.max))

        return (
            start.astimezone(pytz.utc).replace(tzinfo=None),
            end.astimezone(pytz.utc).replace(tzinfo=None),
            today,
        )

    @http.route('/hr_enhancement/attendance_banner', type='json', auth='user')
    def attendance_banner(self, **kwargs):
        Attendance = request.env['hr.attendance']
        Employee = request.env['hr.employee']

        start, end, today = self._today_bounds_utc()

        marcas = Attendance.search([
            ('check_in', '>=', start),
            ('check_in', '<=', end),
        ])

        presentes = marcas.filtered(lambda a: a.type_income != 'F')
        tarde = marcas.filtered(lambda a: a.type_income == 'PT')
        faltas = marcas.filtered(lambda a: a.type_income == 'F')
        sin_salida = presentes.filtered(lambda a: not a.check_out)

        # Quién todavía no apareció: activos sin ninguna marca del día.
        activos = Employee.search([('state', '=', 'active')])
        con_marca = marcas.mapped('employee_id')
        sin_marcar = activos - con_marca

        por_sede = []
        for site in request.env['hr.work.site'].search([('active', '=', True)]):
            cantidad = len(presentes.filtered(
                lambda a, s=site: a.employee_id.work_site_id == s))

            if cantidad:
                por_sede.append((site.name, cantidad))

        eventuales = len(presentes.filtered(
            lambda a: a.employee_id.employee_type == 'eventual'))

        return {'html': self._render(
            today, len(presentes), len(tarde), len(faltas),
            len(sin_salida), len(sin_marcar), por_sede, eventuales)}

    def _render(self, today, presentes, tarde, faltas, sin_salida,
                sin_marcar, por_sede, eventuales):
        dias = ['lunes', 'martes', 'miércoles', 'jueves', 'viernes',
                'sábado', 'domingo']

        chips = ''.join(
            '<span class="o_att_banner_chip">%s <b>%s</b></span>' % (nombre, cant)
            for nombre, cant in por_sede
        )

        if eventuales:
            chips += ('<span class="o_att_banner_chip">Eventuales <b>%s</b></span>'
                      % eventuales)

        def bloque(valor, etiqueta, clase=''):
            return (
                '<div class="o_att_banner_stat %s">'
                '<span class="o_att_banner_value">%s</span>'
                '<span class="o_att_banner_label">%s</span>'
                '</div>' % (clase, valor, etiqueta)
            )

        return """
<div class="o_att_banner">
  <div class="o_att_banner_head">
    <span class="o_att_banner_today">Hoy</span>
    <span class="o_att_banner_date">%(dia)s %(fecha)s</span>
    %(chips)s
  </div>
  <div class="o_att_banner_stats">
    %(presentes)s
    %(tarde)s
    %(faltas)s
    %(sin_salida)s
    %(sin_marcar)s
  </div>
</div>
        """ % {
            'dia': dias[today.weekday()],
            'fecha': today.strftime('%d/%m/%Y'),
            'chips': chips,
            'presentes': bloque(presentes, 'Asistieron', 'o_att_ok'),
            'tarde': bloque(tarde, 'Llegaron tarde', 'o_att_late'),
            'faltas': bloque(faltas, 'Faltas', 'o_att_absent'),
            'sin_salida': bloque(sin_salida, 'Sin marcar salida', 'o_att_open'),
            'sin_marcar': bloque(sin_marcar, 'Sin registro', 'o_att_none'),
        }
