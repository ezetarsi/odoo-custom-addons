# -*- coding: utf-8 -*-
"""Resumen del día arriba de los listados de asistencia.

Usa `banner_route`, el mecanismo nativo de Odoo: la vista declara una ruta
y el cliente inserta el HTML que devuelve encima de la lista o el kanban.

El alcance viaja en la URL de esa ruta (`?scope=LV`) porque `banner_route`
no recibe el dominio de la acción ni su contexto. Por eso cada listado
tiene su propia vista con su ruta: si todas compartieran una, el resumen
mezclaría Lavalle, Depósito y eventuales en un solo número.
"""

from datetime import datetime, time

import pytz

from odoo import http, fields
from odoo.http import request

DEFAULT_TZ = 'America/Argentina/Buenos_Aires'

# Alcance -> (etiqueta, filtro sobre hr.employee)
SCOPES = {
    'FIJOS': (
        'Personal fijo',
        [('employee_type', '=', 'employee')],
    ),
    'LV': (
        'Lavalle',
        [('employee_type', '=', 'employee'),
         ('work_site_id.code', '=ilike', 'LV')],
    ),
    'DEP': (
        'Depósito',
        [('employee_type', '=', 'employee'),
         ('work_site_id.code', '=ilike', 'DEP')],
    ),
    'EVENTUAL': (
        'Eventuales',
        [('employee_type', '=', 'eventual')],
    ),
}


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
        # En una ruta JSON los parámetros de la URL no entran en `params`,
        # hay que leerlos del request de werkzeug.
        scope = (request.httprequest.args.get('scope') or 'FIJOS').upper()
        label, employee_domain = SCOPES.get(scope, SCOPES['FIJOS'])

        start, end, today = self._today_bounds_utc()

        # El mismo filtro, aplicado a las asistencias del día
        attendance_domain = [
            ('check_in', '>=', start),
            ('check_in', '<=', end),
        ] + [('employee_id.%s' % campo, op, val)
             for campo, op, val in employee_domain]

        marcas = request.env['hr.attendance'].search(attendance_domain)

        # Se cuenta gente, no marcas: quien entra y sale dos veces en el
        # día (turno partido, o una corrección cargada a mano) tiene dos
        # registros y antes sumaba dos veces. Así el resumen cierra contra
        # el plantel en vez de dar más presentes que empleados.
        presentes = marcas.filtered(
            lambda a: a.type_income != 'F').mapped('employee_id')
        tarde = marcas.filtered(
            lambda a: a.type_income == 'PT').mapped('employee_id')
        faltas = marcas.filtered(
            lambda a: a.type_income == 'F').mapped('employee_id')

        # Una falta cargada no borra el hecho de que la persona marcó: si
        # tiene las dos cosas manda la marca real.
        faltas = faltas - presentes

        sin_salida = marcas.filtered(
            lambda a: a.type_income != 'F' and not a.check_out
        ).mapped('employee_id')

        # Quién todavía no apareció, dentro del mismo alcance
        activos = request.env['hr.employee'].search(
            employee_domain + [('state', '=', 'active')])
        sin_marcar = activos - marcas.mapped('employee_id')

        return {'html': self._render(
            today, label, len(activos), len(presentes), len(tarde),
            len(faltas), len(sin_salida), len(sin_marcar))}

    def _render(self, today, label, plantel, presentes, tarde, faltas,
                sin_salida, sin_marcar):
        dias = ['lunes', 'martes', 'miércoles', 'jueves', 'viernes',
                'sábado', 'domingo']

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
    <span class="o_att_banner_scope">%(alcance)s</span>
    <span class="o_att_banner_chip">Plantel activo <b>%(plantel)s</b></span>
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
            'alcance': label,
            'plantel': plantel,
            'presentes': bloque(presentes, 'Asistieron', 'o_att_ok'),
            'tarde': bloque(tarde, 'Llegaron tarde', 'o_att_late'),
            'faltas': bloque(faltas, 'Faltas', 'o_att_absent'),
            'sin_salida': bloque(sin_salida, 'Sin marcar salida', 'o_att_open'),
            'sin_marcar': bloque(sin_marcar, 'Sin registro', 'o_att_none'),
        }
