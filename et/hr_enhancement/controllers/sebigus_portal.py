# -*- coding: utf-8 -*-

import json
import logging
import time

from odoo import http, _, fields, SUPERUSER_ID
from odoo.exceptions import UserError, ValidationError
from odoo.http import request

_logger = logging.getLogger(__name__)


class SebigusPortal(http.Controller):

    @http.route('/sebigus_portal', type='http', auth='public', website=True, methods=['GET', 'POST'])
    def sebigus_portal_access(self, **post):
        msg = None

        portal_ok = request.session.get('sebigus_portal_ok')
        portal_until = request.session.get('sebigus_portal_until', 0)
        if portal_ok and portal_until > time.time():
            return request.redirect('/sebigus-internal')

        request.session.pop('sebigus_portal_ok', None)
        request.session.pop('sebigus_portal_until', None)
        if request.httprequest.method == 'POST':
            configured_password = (
                request.env['ir.config_parameter']
                .sudo()
                .get_param('hr_enhancement.portal_seb_password')
                or ''
            )

            entered_password = post.get('password') or ''
            if configured_password and entered_password == configured_password:
                request.session['sebigus_portal_ok'] = True
                request.session['sebigus_portal_until'] = (
                    time.time() + (5 * 60 * 60)
                )

                return request.redirect('/sebigus-internal')
            msg = _("Contraseña incorrecta. Intenta nuevamente.")

        return request.render(
            'hr_enhancement.sebigus_portal',
            {
                'msg': msg,
            }
        )

    @http.route('/sebigus-internal', type='http', auth='public', website=True, methods=['GET'])
    def sebigus_internal(self, **kwargs):
        portal_ok = request.session.get('sebigus_portal_ok')
        portal_until = request.session.get('sebigus_portal_until', 0)

        if not portal_ok or portal_until <= time.time():
            request.session.pop('sebigus_portal_ok', None)
            request.session.pop('sebigus_portal_until', None)

            return request.redirect('/sebigus_portal')
        work_areas = request.env['hr.work.area'].sudo().search([('active', '=', True)], order='sequence asc, name asc')
        license_types = request.env['hr.license.type'].sudo().search([('active', '=', True)], order='name asc')
        today = fields.Date.context_today(request.env.user)
        today_string = fields.Date.to_string(today)

        # Mensajes de la última solicitud enviada (se muestran una sola vez)
        success_message = request.session.pop('sebigus_license_success', None)
        error_message = request.session.pop('sebigus_license_error', None)

        return request.render(
            'hr_enhancement.sebigus_internal',
            {
                'work_areas': work_areas,
                'license_types': license_types,
                'today': today_string,
                'section': kwargs.get('section') or '',
                'success_message': success_message,
                'error_message': error_message,
            }
        )
        
    @http.route('/sebigus/employees/search', type='http', auth='public', website=True, methods=['GET'], csrf=False)
    def sebigus_employee_search(self, term='', **kwargs):
        portal_ok = request.session.get('sebigus_portal_ok')
        portal_until = request.session.get('sebigus_portal_until', 0)
        


        # Solo permitir búsquedas con la sesión del portal activa
        if not portal_ok or portal_until <= time.time():
            response_data = {
                'success': False,
                'message': 'Sesión vencida.',
                'items': [],
            }

            return request.make_response(
                json.dumps(response_data),
                headers=[
                    ('Content-Type', 'application/json; charset=utf-8'),
                    ('Cache-Control', 'no-store'),
                ],
                status=403,
            )

        term = (term or '').strip()
        if len(term) < 2:
            response_data = {'success': True, 'items': []}
            return request.make_response(
                json.dumps(response_data),
                headers=[
                    ('Content-Type', 'application/json; charset=utf-8'),
                    ('Cache-Control', 'no-store'),
                ],
            )

        employees = request.env['hr.employee'].sudo().search([('state', '!=', 'inactive'), ('name', 'ilike', term)], limit=10, order='name asc')
        items = []

        for employee in employees:
            work_area = employee.work_area_id
            items.append({
                'id': employee.id,
                'name': employee.name or '',
                'work_area_id': work_area.id if work_area else False,
                'work_area_name': work_area.name if work_area else '',
                'job_title': employee.job_title or '',
            })

        response_data = {
            'success': True,
            'items': items,
        }

        return request.make_response(
            json.dumps(response_data, ensure_ascii=False),
            headers=[
                ('Content-Type', 'application/json; charset=utf-8'),
                ('Cache-Control', 'no-store'),
            ],
        )
        
    @http.route('/sebigus-internal/license/create', type='http', auth='public', website=True, methods=['POST'], csrf=True)
    def sebigus_create_license(self, **post):
        portal_ok = request.session.get('sebigus_portal_ok')
        portal_until = request.session.get('sebigus_portal_until', 0)

        if not portal_ok or portal_until <= time.time():
            request.session.pop('sebigus_portal_ok', None)
            request.session.pop('sebigus_portal_until', None)
            return request.redirect('/sebigus_portal')

        try:
            username = (post.get('username') or '').strip()
            notes = (post.get('notes') or '').strip()
            employee_id_value = post.get('employee_id')
            license_type_id_value = post.get('license_type_id')
            work_area_id_value = post.get('work_area_id')
            start_date_value = post.get('start_date')
            end_date_value = post.get('end_date')

            # ---------------------------------------------------------
            # Empleado: puede existir o puede quedar solamente el nombre
            # ---------------------------------------------------------
            employee = False
            if employee_id_value:
                try:
                    employee_id = int(employee_id_value)
                except (TypeError, ValueError):
                    employee_id = False

                if employee_id:
                    employee = request.env['hr.employee'].sudo().search(
                        [
                            ('id', '=', employee_id),
                            ('state', '!=', 'inactive'),
                        ],
                        limit=1,
                    )

                if not employee:
                    raise ValueError(
                        'El empleado seleccionado no existe o está inactivo.'
                    )

            if not employee and not username:
                raise ValueError(
                    'Debe seleccionar un empleado o escribir su nombre.'
                )

            # ---------------------------------------------------------
            # Tipo de licencia
            # ---------------------------------------------------------
            try:
                license_type_id = int(license_type_id_value or 0)
            except (TypeError, ValueError):
                license_type_id = 0

            license_type = request.env['hr.license.type'].sudo().search(
                [
                    ('id', '=', license_type_id),
                    ('active', '=', True),
                ],
                limit=1,
            )

            if not license_type:
                raise ValueError(
                    'Debe seleccionar un tipo de licencia válido.'
                )

            # ---------------------------------------------------------
            # Área de trabajo
            # ---------------------------------------------------------
            try:
                work_area_id = int(work_area_id_value or 0)
            except (TypeError, ValueError):
                work_area_id = 0

            work_area = request.env['hr.work.area'].sudo().search(
                [
                    ('id', '=', work_area_id),
                    ('active', '=', True),
                ],
                limit=1,
            )

            if not work_area:
                raise ValueError(
                    'Debe seleccionar un área de trabajo válida.'
                )

            # ---------------------------------------------------------
            # Fechas
            # ---------------------------------------------------------
            try:
                start_date = fields.Date.from_string(start_date_value)
                end_date = fields.Date.from_string(end_date_value)
            except (TypeError, ValueError):
                raise ValueError(
                    'Las fechas ingresadas no son válidas.'
                )

            if not start_date or not end_date:
                raise ValueError(
                    'Debe ingresar la fecha de inicio y la fecha de fin.'
                )

            if end_date < start_date:
                raise ValueError(
                    'La fecha de fin no puede ser anterior '
                    'a la fecha de inicio.'
                )

            # ---------------------------------------------------------
            # Crear solicitud
            # ---------------------------------------------------------
            employee_name = (employee.name if employee else username)
            license_vals = {
                'employee_id': employee.id if employee else False,
                'employee_name': employee_name,
                'license_type_id': license_type.id,
                'work_area_id': work_area.id,
                'start_date': start_date,
                'end_date': end_date,
                'description': notes,
                'reason': notes[:255] if notes else False,
            }

            # Se crea como OdooBot para que el chatter no quede firmado
            # por el usuario público del portal.
            license_record = (
                request.env['hr.license']
                .with_user(SUPERUSER_ID)
                .create(license_vals)
            )
            # Pasa de Borrador a Pendiente y notifica a RRHH
            license_record.action_confirm()
            request.session['sebigus_license_success'] = ('La solicitud de licencia fue enviada correctamente a RRHH.')
        except (ValueError, ValidationError, UserError) as error:
            # Errores esperables de validación: se muestran tal cual
            request.env.cr.rollback()
            request.session['sebigus_license_error'] = (
                getattr(error, 'name', None) or str(error)
            )
        except Exception:
            # Cualquier otro error se registra y se muestra genérico
            request.env.cr.rollback()
            _logger.exception(
                'Error creando la solicitud de licencia desde el portal.'
            )
            request.session['sebigus_license_error'] = (
                'No se pudo registrar la solicitud. '
                'Intente nuevamente o comuníquese con RRHH.'
            )
        return request.redirect(
            '/sebigus-internal?section=rrhh'
        )