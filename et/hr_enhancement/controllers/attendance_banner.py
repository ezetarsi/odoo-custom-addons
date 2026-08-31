# -*- coding: utf-8 -*-
"""Resumen del día arriba de los listados de asistencia.

Usa `banner_route`, el mecanismo nativo de Odoo: la vista declara una ruta
y el cliente inserta el HTML que devuelve encima de la lista o el kanban.

El alcance viaja en la URL de esa ruta (`?scope=LV`) porque `banner_route`
no recibe el dominio de la acción ni su contexto. Por eso cada listado
tiene su propia vista con su ruta: si todas compartieran una, el resumen
mezclaría Lavalle, Depósito y eventuales en un solo número.
"""

from odoo import http, fields
from odoo.http import request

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

# A qué listado lleva el bloque "Sin registro" de cada alcance. Son acciones
# sobre hr.employee con el mismo dominio que usa el conteo, así que lo que se
# abre coincide con el número que se clickeó.
SIN_MARCAR_ACTIONS = {
    'FIJOS': 'hr_enhancement.action_sin_marcar_fijos',
    'LV': 'hr_enhancement.action_sin_marcar_lavalle',
    'DEP': 'hr_enhancement.action_sin_marcar_deposito',
    'EVENTUAL': 'hr_enhancement.action_sin_marcar_eventual',
}


class AttendanceBanner(http.Controller):

    @http.route('/hr_enhancement/attendance_banner', type='json', auth='user')
    def attendance_banner(self, **kwargs):
        # En una ruta JSON los parámetros de la URL no entran en `params`,
        # hay que leerlos del request de werkzeug.
        scope = (request.httprequest.args.get('scope') or 'FIJOS').upper()
        label, employee_domain = SCOPES.get(scope, SCOPES['FIJOS'])

        today = fields.Date.context_today(request.env.user)

        # El mismo filtro, aplicado a las asistencias del día. Se usa
        # `check_in_date`, que es el día LOCAL de la entrada: comparar
        # `check_in` contra un rango en UTC es lo que hacía que una entrada
        # nocturna cayera en el día equivocado.
        attendance_domain = [
            ('check_in_date', '=', today),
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

        # Quién todavía no apareció, dentro del mismo alcance.
        #
        # `!= inactive` y no `= active`: es el mismo criterio que usan los
        # listados de asistencia (`filter_employee_active`). Con `= active`
        # quedaban afuera los empleados en Borrador y Confirmado, y en las
        # sedes donde nadie completó el circuito de estados el resumen
        # mostraba "Plantel 0" con decenas de personas marcando.
        activos = request.env['hr.employee'].search(
            employee_domain + [('state', '!=', 'inactive')])
        sin_marcar = activos - marcas.mapped('employee_id')

        return {'html': self._render(
            today, label, len(activos), len(presentes), len(tarde),
            len(faltas), len(sin_salida), len(sin_marcar),
            SIN_MARCAR_ACTIONS.get(scope, SIN_MARCAR_ACTIONS['FIJOS']))}

    def _render(self, today, label, plantel, presentes, tarde, faltas,
                sin_salida, sin_marcar, accion_sin_marcar):
        dias = ['lunes', 'martes', 'miércoles', 'jueves', 'viernes',
                'sábado', 'domingo']

        def bloque(valor, etiqueta, clase='', accion=None):
            cuerpo = (
                '<span class="o_att_banner_value">%s</span>'
                '<span class="o_att_banner_label">%s</span>'
                % (valor, etiqueta)
            )

            if not accion:
                return ('<div class="o_att_banner_stat %s">%s</div>'
                        % (clase, cuerpo))

            # Un ancla al hash del cliente web y no un botón con JS: el
            # banner llega como HTML suelto, sin widget que le enganche
            # eventos. Odoo escucha el cambio de hash y abre la acción sin
            # recargar la página.
            return (
                '<a class="o_att_banner_stat %s o_att_banner_link" '
                'href="/web#action=%s&amp;model=hr.employee&amp;view_type=list" '
                'title="Ver quiénes son">%s</a>'
                % (clase, accion, cuerpo)
            )

        return """
<div class="o_att_banner">
  <div class="o_att_banner_head">
    <span class="o_att_banner_today">Hoy</span>
    <span class="o_att_banner_date">%(dia)s %(fecha)s</span>
    <span class="o_att_banner_scope">%(alcance)s</span>
    <span class="o_att_banner_chip">Plantel <b>%(plantel)s</b></span>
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
            'sin_marcar': bloque(sin_marcar, 'Sin registro', 'o_att_none',
                                 accion=accion_sin_marcar),
        }
