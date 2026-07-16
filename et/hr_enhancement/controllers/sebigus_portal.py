# -*- coding: utf-8 -*-

import time

from odoo import http, _
from odoo.http import request
import json
import time


class SebigusPortal(http.Controller):

    @http.route(
        '/sebigus_portal',
        type='http',
        auth='public',
        website=True,
        methods=['GET', 'POST'],
    )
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

    @http.route(
        '/sebigus-internal',
        type='http',
        auth='public',
        website=True,
        methods=['GET'],
    )
    def sebigus_internal(self, **kwargs):
        portal_ok = request.session.get('sebigus_portal_ok')
        portal_until = request.session.get('sebigus_portal_until', 0)

        if not portal_ok or portal_until <= time.time():
            request.session.pop('sebigus_portal_ok', None)
            request.session.pop('sebigus_portal_until', None)

            return request.redirect('/sebigus_portal')

        return request.render(
            'hr_enhancement.sebigus_internal',
            {}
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

        employees = request.env['hr.employee'].sudo().search([('active', '=', True), ('name', 'ilike', term)], limit=10, order='name asc')
        items = []
        for employee in employees:
            items.append({
                'id': employee.id,
                'name': employee.name or '',
                'department': employee.department_id.name or '',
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