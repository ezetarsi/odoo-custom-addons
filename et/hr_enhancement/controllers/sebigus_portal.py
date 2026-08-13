# -*- coding: utf-8 -*-

import base64
import json
import logging
import os
import time
import uuid

from datetime import timedelta

from odoo import http, _, fields, SUPERUSER_ID
from odoo.exceptions import UserError, ValidationError
from odoo.http import request

_logger = logging.getLogger(__name__)

# Secciones que tienen URL propia dentro del portal interno
PORTAL_SECTIONS = ('inicio', 'it', 'rrhh')

# Duración de la sesión del portal (5 horas)
PORTAL_SESSION_SECONDS = 5 * 60 * 60

# Adjunto de la solicitud de licencia: solo PDF o Word, hasta 10 MB.
# Se valida la firma del archivo además de la extensión porque el nombre
# lo elige quien sube y se puede renombrar cualquier cosa a .pdf.
MAX_DOCUMENT_SIZE = 10 * 1024 * 1024

DOCUMENT_SIGNATURES = {
    '.pdf': (b'%PDF-',),
    '.doc': (b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1',),
    '.docx': (b'PK\x03\x04',),
}


class SebigusPortal(http.Controller):

    # =================================================================
    # Helpers
    # =================================================================
    def _portal_session_is_valid(self):
        """La sesión del portal sigue vigente."""
        portal_ok = request.session.get('sebigus_portal_ok')
        portal_until = request.session.get('sebigus_portal_until', 0)

        return bool(portal_ok) and portal_until > time.time()

    def _clear_portal_session(self):
        request.session.pop('sebigus_portal_ok', None)
        request.session.pop('sebigus_portal_until', None)

    def _read_license_document(self):
        """Lee y valida el adjunto del formulario de licencias.

        Devuelve (contenido_base64, nombre) o (False, False) si no se
        adjuntó nada, ya que el archivo es opcional.
        """
        upload = request.httprequest.files.get('document')

        if not upload or not upload.filename:
            return False, False

        # Solo el nombre del archivo: el navegador puede mandar una ruta
        filename = os.path.basename(upload.filename.replace('\\', '/')).strip()
        extension = os.path.splitext(filename)[1].lower()

        if extension not in DOCUMENT_SIGNATURES:
            raise ValueError(
                'El archivo adjunto debe ser PDF o Word '
                '(.pdf, .doc o .docx).'
            )

        content = upload.read()

        if not content:
            raise ValueError('El archivo adjunto está vacío.')

        if len(content) > MAX_DOCUMENT_SIZE:
            raise ValueError(
                'El archivo adjunto no puede superar los 10 MB.'
            )

        signatures = DOCUMENT_SIGNATURES[extension]

        if not any(content.startswith(signature) for signature in signatures):
            raise ValueError(
                'El archivo adjunto no es un PDF ni un documento de Word '
                'válido. Verifique que no haya cambiado la extensión.'
            )

        return base64.b64encode(content), filename

    # =================================================================
    # Acceso
    # =================================================================
    @http.route('/sebigus_portal', type='http', auth='public', website=True, methods=['GET', 'POST'])
    def sebigus_portal_access(self, **post):
        msg = None

        if self._portal_session_is_valid():
            return request.redirect('/sebigus-internal/inicio')

        self._clear_portal_session()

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
                    time.time() + PORTAL_SESSION_SECONDS
                )

                return request.redirect('/sebigus-internal/inicio')
            msg = _("Contraseña incorrecta. Intenta nuevamente.")

        return request.render(
            'hr_enhancement.sebigus_portal',
            {
                'msg': msg,
            }
        )

    # =================================================================
    # Portal interno: una URL por sección
    # =================================================================
    @http.route('/sebigus-internal', type='http', auth='public', website=True, methods=['GET'])
    def sebigus_internal_root(self, **kwargs):
        """La raíz siempre lleva al inicio del portal."""
        return request.redirect('/sebigus-internal/inicio')

    @http.route('/sebigus-internal/<string:section>', type='http', auth='public', website=True, methods=['GET'])
    def sebigus_internal(self, section, **kwargs):
        if not self._portal_session_is_valid():
            self._clear_portal_session()

            return request.redirect('/sebigus_portal')

        if section not in PORTAL_SECTIONS:
            return request.redirect('/sebigus-internal/inicio')

        work_areas = request.env['hr.work.area'].sudo().search([('active', '=', True)], order='sequence asc, name asc')
        license_types = request.env['hr.license.type'].sudo().search([('active', '=', True)], order='name asc')
        today_string = fields.Date.to_string(
            fields.Date.context_today(request.env.user)
        )

        # Mensajes de la última solicitud enviada (se muestran una sola vez)
        success_message = request.session.pop('sebigus_license_success', None)
        error_message = request.session.pop('sebigus_license_error', None)

        # Token de un solo uso para el formulario de licencias
        form_token = ''
        if section == 'rrhh':
            form_token = str(uuid.uuid4())
            request.session['sebigus_license_form_token'] = form_token

        return request.render(
            'hr_enhancement.sebigus_internal',
            {
                'work_areas': work_areas,
                'license_types': license_types,
                'today': today_string,
                'section': section,
                'form_token': form_token,
                'success_message': success_message,
                'error_message': error_message,
            }
        )

    # =================================================================
    # Autocompletado de empleados
    # =================================================================
    @http.route('/sebigus/employees/search', type='http', auth='public', website=True, methods=['GET'], csrf=False)
    def sebigus_employee_search(self, term='', **kwargs):
        # Solo permitir búsquedas con la sesión del portal activa
        if not self._portal_session_is_valid():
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

    # =================================================================
    # Alta de la solicitud de licencia
    # =================================================================
    @http.route('/sebigus-internal/license/create', type='http', auth='public', website=True, methods=['POST'], csrf=True)
    def sebigus_create_license(self, **post):
        if not self._portal_session_is_valid():
            self._clear_portal_session()

            return request.redirect('/sebigus_portal')

        # -------------------------------------------------------------
        # Token de un solo uso.
        # Si no coincide, el formulario ya se envió (doble clic, F5 o
        # botón "atrás"): se vuelve al inicio sin registrar nada y sin
        # pisar el mensaje del envío que sí funcionó.
        # -------------------------------------------------------------
        expected_token = request.session.get('sebigus_license_form_token')
        posted_token = post.get('form_token') or ''

        if not expected_token or posted_token != expected_token:
            return request.redirect('/sebigus-internal/inicio')

        request.session.pop('sebigus_license_form_token', None)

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

            employee_name = (employee.name if employee else username)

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
            # Adjunto (opcional): certificado, acta, comprobante...
            # ---------------------------------------------------------
            document_content, document_filename = self._read_license_document()

            # ---------------------------------------------------------
            # Red de seguridad contra duplicados: misma persona, mismo
            # tipo y mismo período cargados hace instantes.
            # ---------------------------------------------------------
            duplicate_domain = [
                ('license_type_id', '=', license_type.id),
                ('start_date', '=', start_date),
                ('end_date', '=', end_date),
                ('create_date', '>=', fields.Datetime.to_string(
                    fields.Datetime.now() - timedelta(minutes=5)
                )),
            ]

            if employee:
                duplicate_domain.append(('employee_id', '=', employee.id))
            else:
                duplicate_domain += [
                    ('employee_id', '=', False),
                    ('employee_name', '=ilike', employee_name),
                ]

            if request.env['hr.license'].sudo().search_count(duplicate_domain):
                request.session['sebigus_license_success'] = (
                    'La solicitud ya estaba registrada, no se generó '
                    'un duplicado.'
                )

                return request.redirect('/sebigus-internal/inicio')

            # ---------------------------------------------------------
            # Crear solicitud
            # ---------------------------------------------------------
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

            if document_content:
                license_vals['document'] = document_content
                license_vals['document_name'] = document_filename

            # Se crea como OdooBot para que el chatter no quede firmado
            # por el usuario público del portal.
            license_record = (
                request.env['hr.license']
                .with_user(SUPERUSER_ID)
                .create(license_vals)
            )

            # Pasa de Borrador a Pendiente y notifica a RRHH.
            # mail_notify_force_send=False deja los correos en la cola del
            # cron: si no, el request queda esperando al servidor SMTP y la
            # página se ve "cargando" durante varios segundos.
            license_record.with_context(
                mail_notify_force_send=False
            ).action_confirm()

            request.session['sebigus_license_success'] = ('La solicitud de licencia fue enviada correctamente a RRHH.')
        except (ValueError, ValidationError, UserError) as error:
            # Errores esperables de validación: se muestran tal cual
            request.env.cr.rollback()
            request.session['sebigus_license_error'] = (
                getattr(error, 'name', None) or str(error)
            )

            return request.redirect('/sebigus-internal/rrhh')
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

            return request.redirect('/sebigus-internal/rrhh')

        return request.redirect('/sebigus-internal/inicio')
