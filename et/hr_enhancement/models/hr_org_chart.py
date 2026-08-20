# -*- coding: utf-8 -*-
"""Datos del organigrama de RRHH.

La jerarquía se arma en tres niveles: Gerente -> Jefe de Área -> Empleados.

Ojo con dos particularidades del modelo de datos de este módulo:

* `Gerente` (hr.manager) es un modelo aparte, no un empleado.
* `parent_id` de hr.employee está reemplazado en la vista por
  `manager_area_id`, así que el organigrama nativo de Odoo no aplica.
"""

from odoo import models, api
from odoo.exceptions import AccessError


class HrEmployeeOrgChart(models.AbstractModel):
    _name = 'hr.org.chart'
    _description = 'Organigrama de RRHH'

    # -----------------------------------------------------------------
    # Helpers
    # -----------------------------------------------------------------
    @api.model
    def _site_domain(self, site_code):
        """Filtro por establecimiento.

        Se compara con =ilike para no depender de si el código quedó
        cargado en mayúscula o minúscula.
        """
        if not site_code:
            return []

        return [('work_site_id.code', '=ilike', site_code)]

    @api.model
    def _get_org_chart_employees(self, site_code=None):
        """Empleados que se dibujan en el organigrama.

        Solo FIJOS: los eventuales no tienen una posición estable en la
        estructura, rotan, y al ser decenas convertían el organigrama en
        una lista interminable. De ellos se muestra únicamente el total.
        """
        domain = [
            ('state', '!=', 'inactive'),
            ('employee_type', '=', 'employee'),
        ] + self._site_domain(site_code)

        return self.env['hr.employee'].search(domain, order='name asc')

    @api.model
    def _count_eventuales(self, site_code=None):
        """Cantidad de eventuales activos del alcance del organigrama."""
        Employee = self.env['hr.employee']

        base = [('state', '!=', 'inactive'), ('employee_type', '=', 'eventual')]

        return {
            'total': Employee.search_count(base + self._site_domain(site_code)),
            # Los eventuales suelen no tener sede cargada: si el total del
            # establecimiento da cero, este número explica por qué.
            'unassigned': Employee.search_count(
                base + [('work_site_id', '=', False)]),
        }

    @api.model
    def _resolve_leader(self, employee):
        """Jefe de área de un empleado.

        Manda el campo del empleado y, si está vacío, se cae al jefe
        cargado en su área de trabajo. Se descarta que alguien figure
        como jefe de sí mismo.
        """
        leader = employee.manager_area_id or employee.work_area_id.employee_id

        if leader and leader.id == employee.id:
            return self.env['hr.employee']

        return leader

    @api.model
    def _employee_card(self, employee):
        """Datos mínimos de un empleado para dibujar su tarjeta."""
        return {
            'id': employee.id,
            'name': employee.name or '',
            'job_title': employee.job_title or '',
            'work_area': employee.work_area_id.name or '',
            'work_site': employee.work_site_id.name or '',
            'is_eventual': employee.employee_type == 'eventual',
        }

    # -----------------------------------------------------------------
    # API para el panel
    # -----------------------------------------------------------------
    @api.model
    def get_org_chart_data(self, site_code=None):
        """Devuelve el organigrama listo para renderizar.

        Cada empleado aparece una sola vez: quien es jefe de alguien
        encabeza su propia rama y no se repite como integrante.
        """
        # El menú ya está restringido, pero la acción se puede invocar por
        # RPC: el organigrama expone la jerarquía completa de la empresa,
        # así que se valida el grupo también acá.
        if not self.env.user.has_group('hr_enhancement.group_hr_administrador'):
            raise AccessError(
                'Solo el Administrador de RRHH puede ver el organigrama.'
            )

        employees = self._get_org_chart_employees(site_code)

        # ---------------------------------------------------------
        # Quién es jefe de quién
        # ---------------------------------------------------------
        leader_by_employee = {}
        leader_ids = set()

        for employee in employees:
            leader = self._resolve_leader(employee)
            leader_by_employee[employee.id] = leader

            if leader:
                leader_ids.add(leader.id)

        # ---------------------------------------------------------
        # Armado de las ramas por jefe de área
        # ---------------------------------------------------------
        # branches: clave -> datos de la rama
        # La clave es el id del jefe, o ('no_leader', id_gerente) para
        # los empleados que no tienen jefe cargado.
        branches = {}

        def _get_branch(key, leader, manager):
            if key not in branches:
                # No tener jefe de área no siempre es un dato faltante:
                # si hay gerente, esa gente le reporta directo.
                if leader:
                    leader_role = 'Jefe de Área'
                    leader_name = leader.name
                    leader_hint = ''
                elif manager:
                    leader_role = 'Reporte directo'
                    leader_name = 'Equipo directo de la gerencia'
                    leader_hint = 'Sin jefe de área intermedio.'
                else:
                    leader_role = 'Pendiente'
                    leader_name = 'Equipo sin asignar'
                    leader_hint = (
                        'Falta cargar el gerente o el jefe de área '
                        'en la ficha de estos empleados.'
                    )

                branches[key] = {
                    'key': str(key),
                    'leader': self._employee_card(leader) if leader else False,
                    'leader_role': leader_role,
                    'leader_name': leader_name,
                    'leader_hint': leader_hint,
                    'leader_area': (
                        leader.work_area_id.name if leader else ''
                    ),
                    'manager_id': manager.id if manager else 0,
                    'manager_name': (
                        manager.name if manager else 'Sin gerente asignado'
                    ),
                    # Solo es un hueco de carga si no hay ni jefe ni gerente
                    'is_unassigned': not leader and not manager,
                    'is_direct': not leader and bool(manager),
                    'employees': [],
                }

            return branches[key]

        for employee in employees:
            # Los jefes encabezan su rama, no se listan como integrantes
            if employee.id in leader_ids:
                leader = employee
                _get_branch(employee.id, leader, employee.hr_manager_id)
                continue

            leader = leader_by_employee[employee.id]

            if leader:
                manager = leader.hr_manager_id
                key = leader.id
            else:
                # Sin jefe: se agrupa igual bajo su propio gerente para
                # no perder ese dato.
                manager = employee.hr_manager_id
                key = 'no_leader_%s' % (manager.id or 0)

            branch = _get_branch(key, leader, manager)
            branch['employees'].append(self._employee_card(employee))

        # ---------------------------------------------------------
        # Agrupado de las ramas por gerente
        # ---------------------------------------------------------
        managers = {}

        for branch in branches.values():
            manager_id = branch['manager_id']

            if manager_id not in managers:
                managers[manager_id] = {
                    'id': manager_id,
                    'name': branch['manager_name'],
                    'is_unassigned': not manager_id,
                    'branches': [],
                    'employee_count': 0,
                }

            branch['employee_count'] = len(branch['employees'])
            managers[manager_id]['branches'].append(branch)

            # Total de la rama: integrantes más el jefe que la encabeza
            managers[manager_id]['employee_count'] += (
                branch['employee_count'] + (1 if branch['leader'] else 0)
            )

        # ---------------------------------------------------------
        # Orden: gerentes por nombre, "sin asignar" siempre al final
        # ---------------------------------------------------------
        for manager in managers.values():
            manager['branches'].sort(
                key=lambda branch: (not branch['leader'], branch['leader_name'])
            )

        manager_list = sorted(
            managers.values(),
            key=lambda manager: (manager['is_unassigned'], manager['name']),
        )

        site = self.env['hr.work.site']

        if site_code:
            site = site.sudo().search(
                [('code', '=ilike', site_code)], limit=1)

        return {
            'managers': manager_list,
            'total_employees': len(employees),
            'total_managers': len([m for m in manager_list if not m['is_unassigned']]),
            'total_leaders': len(leader_ids),
            'eventuales': self._count_eventuales(site_code),
            'site_name': site.name if site else '',
            'site_code': site_code or '',
        }
