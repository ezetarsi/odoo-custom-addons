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

# Alcance -> (etiqueta, filtro sobre hr.employee, filtro sobre hr.attendance)
#
# Son dos filtros distintos y no uno derivado del otro, porque miden cosas
# distintas:
#
# * El PLANTEL de Lavalle es la gente que puede estar en Lavalle, y eso
#   sale de la ficha: el establecimiento principal O los establecimientos
#   asignados. Quien tiene las dos sedes asignadas cuenta en los dos
#   plantel, así que la suma da más que el total de empleados: es a
#   propósito, cada resumen contesta "quién puede estar acá hoy".
# * Las MARCAS de Lavalle son las que se ficharon en Lavalle, y eso sale
#   del establecimiento de la propia marca. Quien está asignado a Depósito
#   y ese día fue a Lavalle trabajó en Lavalle, y ahí tiene que contarse.
SCOPES = {
    'FIJOS': (
        'Personal fijo',
        [('employee_type', '=', 'employee')],
        [('employee_id.employee_type', '=', 'employee')],
    ),
    'LV': (
        'Lavalle',
        [('employee_type', '=', 'employee'),
         '|', ('work_site_id.code', '=ilike', 'LV'),
              ('work_site_ids.code', '=ilike', 'LV')],
        [('employee_id.employee_type', '=', 'employee'),
         '|', ('work_site_id.code', '=ilike', 'LV'),
              '&', ('work_site_id', '=', False),
                   ('employee_id.work_site_id.code', '=ilike', 'LV')],
    ),
    'DEP': (
        'Depósito',
        [('employee_type', '=', 'employee'),
         '|', ('work_site_id.code', '=ilike', 'DEP'),
              ('work_site_ids.code', '=ilike', 'DEP')],
        [('employee_id.employee_type', '=', 'employee'),
         '|', ('work_site_id.code', '=ilike', 'DEP'),
              '&', ('work_site_id', '=', False),
                   ('employee_id.work_site_id.code', '=ilike', 'DEP')],
    ),
    'EVENTUAL': (
        'Eventuales',
        [('employee_type', '=', 'eventual')],
        [('employee_id.employee_type', '=', 'eventual')],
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

# Ídem para el bloque "De licencia": abre el mismo alcance, pero mostrando
# el motivo al lado de cada nombre.
LICENCIA_ACTIONS = {
    'FIJOS': 'hr_enhancement.action_con_licencia_fijos',
    'LV': 'hr_enhancement.action_con_licencia_lavalle',
    'DEP': 'hr_enhancement.action_con_licencia_deposito',
    'EVENTUAL': 'hr_enhancement.action_con_licencia_eventual',
}

# El camino de vuelta, por alcance.
#
# Los dos bloques de arriba abren sus listados por el hash del cliente web
# (/web#action=...), y eso arranca una navegación nueva: el breadcrumb
# queda en blanco y desde el listado no hay forma de volver salvo el botón
# del navegador. Este mapa es lo que repone ese camino.
BACK_ACTIONS = {
    'FIJOS': ('hr_attendance.hr_attendance_action', 'Todos los Fijos'),
    'LV': ('hr_enhancement.action_attendance_lavalle', 'Asistencia Lavalle'),
    'DEP': ('hr_enhancement.action_attendance_deposito', 'Asistencia Depósito'),
    'EVENTUAL': ('hr_enhancement.action_attendance_eventual',
                 'Asistencias Eventuales'),
}


class AttendanceBanner(http.Controller):

    # Odoo 19: `type='json'` pasó a llamarse `jsonrpc`.
    #
    # Además 19 dejó de procesar `banner_route` en las vistas: el banner se
    # va a rehacer como componente OWL que llama a esta ruta con `scope` en
    # los parámetros. Mientras tanto se sigue aceptando el alcance en la URL,
    # que es como lo mandaba el mecanismo viejo.
    @http.route('/hr_enhancement/attendance_banner', type='jsonrpc', auth='user')
    def attendance_banner(self, scope=None, **kwargs):
        scope = (
            scope or request.httprequest.args.get('scope') or 'FIJOS').upper()
        label, employee_domain, attendance_domain = SCOPES.get(
            scope, SCOPES['FIJOS'])

        today = fields.Date.context_today(request.env.user)

        # Las marcas del día en ESTE establecimiento. Se usa
        # `check_in_date`, que es el día LOCAL de la entrada: comparar
        # `check_in` contra un rango en UTC es lo que hacía que una entrada
        # nocturna cayera en el día equivocado.
        marcas = request.env['hr.attendance'].search(
            [('check_in_date', '=', today)] + attendance_domain)

        # Se cuenta gente, no marcas: quien entra y sale dos veces en el
        # día (turno partido, o una corrección cargada a mano) tiene dos
        # registros y antes sumaba dos veces. Así el resumen cierra contra
        # el plantel en vez de dar más presentes que empleados.
        # Las ausencias entran como asistencias con entrada = salida. No son
        # presentes ni faltas: son días sin jornada, y se cuentan aparte.
        ausencias = request.env['hr.attendance'].ABSENCE_INCOME_TYPES

        presentes = marcas.filtered(
            lambda a: a.type_income not in ausencias).mapped('employee_id')
        tarde = marcas.filtered(
            lambda a: a.type_income == 'PT').mapped('employee_id')
        faltas = marcas.filtered(
            lambda a: a.type_income == 'F').mapped('employee_id')

        # Una falta cargada no borra el hecho de que la persona marcó: si
        # tiene las dos cosas manda la marca real.
        faltas = faltas - presentes

        sin_salida = marcas.filtered(
            lambda a: a.type_income not in ausencias and not a.check_out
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

        # Se mira la licencia del empleado y no solo la marca generada: si
        # la licencia se aprobó hoy a la tarde, o cae en un día que la
        # generación no cubre, la persona igual tiene que salir de "Sin
        # registro". Estar de licencia y haber venido igual manda la marca.
        con_licencia = activos.filtered('on_leave_today') - presentes

        # Permisos del día. Los parciales cuentan aunque la persona esté
        # presente -justamente vino, pero no la jornada completa-, así que
        # no se restan de `presentes`.
        permisos = request.env['hr.absence'].sudo().search([
            ('date', '=', today),
            ('employee_id', 'in', activos.ids),
        ])
        con_permiso = permisos.mapped('employee_id')

        # Una llegada tarde autorizada no es una llegada tarde: si se
        # cuenta igual, el indicador deja de servir para detectar problemas.
        tarde = tarde - permisos.filtered(
            lambda p: p.absence_type == 'late').mapped('employee_id')

        # Para saber quién NO apareció no alcanza con las marcas de esta
        # sede: el de Lavalle que ese día fue a Depósito y fichó allá vino a
        # trabajar, y reclamarle la marca sería un error. Por eso acá se
        # miran todas sus marcas del día, sin filtrar por establecimiento.
        marcaron_hoy = request.env['hr.attendance'].search([
            ('check_in_date', '=', today),
            ('employee_id', 'in', activos.ids),
        ]).mapped('employee_id')

        # A quien no se espera hoy tampoco se le reclama: licencia vigente
        # o permiso de día completo.
        sin_marcar = (
            activos
            - marcaron_hoy
            - activos.filtered('absent_all_day_today')
        )

        return {'html': self._render(
            today, label, len(activos), len(presentes), len(tarde),
            len(faltas), len(con_licencia), len(con_permiso),
            len(sin_salida), len(sin_marcar),
            LICENCIA_ACTIONS.get(scope, LICENCIA_ACTIONS['FIJOS']),
            SIN_MARCAR_ACTIONS.get(scope, SIN_MARCAR_ACTIONS['FIJOS']))}

    @http.route('/hr_enhancement/attendance_back_banner', type='jsonrpc', auth='user')
    def attendance_back_banner(self, scope=None, **kwargs):
        """Enlace de vuelta arriba de los listados que abre el resumen.

        Mismo mecanismo que el resumen -`banner_route`- y por el mismo
        motivo va una vista por alcance: la ruta no recibe el contexto de
        la acción, así que el alcance tiene que viajar en la URL.

        Se vuelve a la vista lista y no a la kanban porque es la que deja
        cargar la marca que falta ahí mismo, que es a lo que se venía.
        """
        scope = (
            scope or request.httprequest.args.get('scope') or 'FIJOS').upper()
        accion, etiqueta = BACK_ACTIONS.get(scope, BACK_ACTIONS['FIJOS'])

        return {'html': """
<div class="o_att_banner o_att_back_banner">
  <a class="o_att_back_link"
     href="/web#action=%(accion)s&amp;model=hr.attendance&amp;view_type=list">
    &#8249; Volver a %(etiqueta)s
  </a>
</div>
        """ % {'accion': accion, 'etiqueta': etiqueta}}

    def _render(self, today, label, plantel, presentes, tarde, faltas,
                con_licencia, con_permiso, sin_salida, sin_marcar,
                accion_licencia, accion_sin_marcar):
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
    %(licencia)s
    %(permiso)s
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
            'licencia': bloque(con_licencia, 'De licencia', 'o_att_leave',
                               accion=accion_licencia),
            # Sin enlace a propósito: el listado de permisos no se puede
            # acotar al alcance del resumen, y un número que al abrirlo
            # muestra otra cosa confunde más de lo que ayuda.
            'permiso': bloque(con_permiso, 'Con permiso', 'o_att_permit'),
            'sin_salida': bloque(sin_salida, 'Sin marcar salida', 'o_att_open'),
            'sin_marcar': bloque(sin_marcar, 'Sin registro', 'o_att_none',
                                 accion=accion_sin_marcar),
        }
