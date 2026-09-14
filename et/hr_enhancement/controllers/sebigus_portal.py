# -*- coding: utf-8 -*-

import base64
import json
import logging
import os
import time
import uuid

from datetime import timedelta

from markupsafe import Markup

from odoo import http, _, fields, SUPERUSER_ID
from odoo.exceptions import UserError, ValidationError
from odoo.http import request

# Las opciones de destino y tipo de compra las define el modelo: acá solo
# se importan para ofrecerlas en el formulario y validar el envío contra la
# misma lista. Si se escribieran de nuevo, un cambio en el modelo dejaría
# el portal ofreciendo opciones que el alta después rechaza.
from odoo.addons.hr_enhancement.models.purchase_internal_request import (
    DESTINATIONS,
    PURCHASE_TYPES,
)

_logger = logging.getLogger(__name__)

# Secciones que tienen URL propia dentro del portal interno
PORTAL_SECTIONS = ('inicio', 'it', 'rrhh', 'compras')

# Grupos de soporte que solo se ofrecen para ciertas opciones del portal.
#
# La clave es el código del grupo (it.team.code) y el valor, las opciones en
# las que tiene sentido elegirlo. Un grupo que no figure acá se ofrece
# siempre. La regla vive en un solo lugar: de acá salen tanto las opciones
# que el navegador muestra como la validación del envío, así no pueden
# discrepar.
TEAM_CODE_REQUEST_TYPES = {
    'SPOD': ('malfunction', 'other'),
}

# Opciones del portal de IT que solo ve quien trabaja en un área marcada
# como «puede pedir altas y bajas de personal».
STAFF_REQUEST_TYPES = ('onboarding', 'offboarding')

# Cómo se nombra cada dato en el ticket. «Persona» y «Fecha» a secas no le
# dicen nada al técnico: en un alta es quien entra y cuándo empieza; en una
# baja, quién se va y cuál es su último día.
STAFF_FIELD_LABELS = {
    'onboarding': {
        'person': 'Usuario a ingresar',
        'date': 'Fecha de ingreso',
    },
    'offboarding': {
        'person': 'Usuario a dar de baja',
        'date': 'Último día',
    },
}

# Estados de it.assignment que el portal ofrece como «lo que tenés».
#
# Se incluye el borrador a propósito: es el estado por defecto al crear la
# asignación, y si no se muestra, alguien que sí tiene el equipo en el
# escritorio ve un desplegable vacío. Al lado de cada uno se aclara en qué
# estado está, así IT ve de una que la entrega quedó sin confirmar.
PORTAL_ASSIGNMENT_STATES = ('draft', 'reserved', 'active')

# Cómo se le nombra a cada estado en el desplegable del portal. «Entregada»
# no lleva aclaración: es el caso normal y no hay nada que avisar.
ASSIGNMENT_STATE_LABELS = {
    'draft': 'sin confirmar la entrega',
    'reserved': 'reservada, todavía sin entregar',
}

# Duración de la sesión del portal (5 horas)
PORTAL_SESSION_SECONDS = 5 * 60 * 60

# Quiénes pueden usar el portal interno.
#
# Solo empleados FIJOS en actividad. Los eventuales no cargan licencias por
# acá: rotan, muchos ni siquiera tienen la ficha completa (el lector los da
# de alta con nombre y DNI nada más) y sus ausencias se manejan de otra forma.
#
# Va como constante y no repetido en cada búsqueda para que las tres
# validaciones —el autocompletado y los dos controles del alta— no se
# desincronicen: si una sola queda floja, alcanza para saltear el filtro
# mandando el id por POST.
PORTAL_EMPLOYEE_DOMAIN = [
    ('state', '!=', 'inactive'),
    ('employee_type', '=', 'employee'),
]

# Adjunto de la solicitud de licencia: solo PDF o Word, hasta 10 MB.
# Se valida la firma del archivo además de la extensión porque el nombre
# lo elige quien sube y se puede renombrar cualquier cosa a .pdf.
MAX_DOCUMENT_SIZE = 10 * 1024 * 1024

DOCUMENT_SIGNATURES = {
    '.pdf': (b'%PDF-',),
    '.doc': (b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1',),
    '.docx': (b'PK\x03\x04',),
}

# El adjunto del ticket de IT admite además capturas de pantalla, que para
# una incidencia suelen explicar más que tres párrafos.
TICKET_ATTACHMENT_SIGNATURES = {
    '.pdf': (b'%PDF-',),
    '.png': (b'\x89PNG\r\n\x1a\n',),
    '.jpg': (b'\xff\xd8\xff',),
    '.jpeg': (b'\xff\xd8\xff',),
}

# La solicitud de compra sube fotos: la caja, la etiqueta, el repuesto roto.
# Solo imágenes, y varias, porque una sola casi nunca alcanza para que
# Compras entienda qué hay que comprar.
PURCHASE_PHOTO_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.webp')

MAX_PURCHASE_PHOTOS = 5

# Mimetype por extensión. Se escribe al crear el adjunto en vez de dejar
# que Odoo lo adivine: de eso depende que /web/image la sirva como imagen
# y que la miniatura del formulario se vea.
PURCHASE_PHOTO_MIMETYPES = {
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.webp': 'image/webp',
}

# Tope de ítems por pedido. No hay un motivo de negocio: es para que un
# envío armado a mano no cargue mil líneas de una.
MAX_PURCHASE_LINES = 20

# Qué le preguntamos al empleado en castellano llano -> cómo se traduce a un
# ticket. `ask_severity` marca las opciones donde tiene sentido preguntar
# impacto y urgencia; en el resto se usan los valores por defecto.
IT_REQUEST_TYPES = {
    'malfunction': {
        'ticket_type': 'incident',
        'ask_severity': True,
        'impact': 'low',
        'urgency': 'medium',
    },
    'equipment': {
        'ticket_type': 'request',
        'ask_severity': False,
        'impact': 'low',
        'urgency': 'low',
    },
    'software': {
        'ticket_type': 'request',
        'ask_severity': False,
        'impact': 'low',
        'urgency': 'low',
    },
    'return': {
        'ticket_type': 'return',
        'ask_severity': False,
        'impact': 'low',
        'urgency': 'low',
    },
    # El alta la pide RRHH o el jefe del área: la persona todavía no existe
    # en Odoo, así que sus datos viajan como texto y los carga IT.
    'onboarding': {
        'ticket_type': 'request',
        'ask_severity': False,
        'impact': 'low',
        'urgency': 'medium',
    },
    'offboarding': {
        'ticket_type': 'return',
        'ask_severity': False,
        'impact': 'low',
        'urgency': 'medium',
    },
    'other': {
        'ticket_type': 'incident',
        'ask_severity': True,
        'impact': 'low',
        'urgency': 'low',
    },
}

VALID_IMPACT = ('low', 'medium', 'high')
VALID_URGENCY = ('low', 'medium', 'high')

# Qué puede pedir un empleado, en su idioma y no en el nuestro.
#
# Es una lista fija a propósito: el catálogo de IT tiene modelos concretos
# («Notebook Lenovo T14 16GB») que el empleado no conoce ni tiene por qué
# elegir. Acá pide «una portátil» y el modelo lo decide IT al entregar.
IT_EQUIPMENT_GROUPS = [
    {
        'label': 'Equipos',
        'items': [
            ('portatil', 'Portátil / Notebook'),
            ('pc', 'PC de escritorio'),
            ('monitor', 'Monitor'),
            ('telefono', 'Teléfono'),
        ],
    },
    {
        'label': 'Periféricos de oficina',
        'items': [
            ('mouse', 'Mouse'),
            ('teclado', 'Teclado'),
            ('auriculares', 'Auriculares'),
            ('webcam', 'Cámara web'),
            ('docking', 'Docking / Base para notebook'),
        ],
    },
    {
        'label': 'Impresión y conectividad',
        'items': [
            ('impresora', 'Impresora'),
            ('toner', 'Tóner o cartucho'),
            ('cable', 'Cable o adaptador'),
            ('almacenamiento', 'Pendrive o disco externo'),
        ],
    },
]

IT_EQUIPMENT_LABELS = {
    code: label
    for group in IT_EQUIPMENT_GROUPS
    for code, label in group['items']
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

    def _read_ticket_attachment(self):
        """Lee y valida el adjunto del ticket de IT. Es opcional."""
        upload = request.httprequest.files.get('attachment')

        if not upload or not upload.filename:
            return False, False

        filename = os.path.basename(upload.filename.replace('\\', '/')).strip()
        extension = os.path.splitext(filename)[1].lower()

        if extension not in TICKET_ATTACHMENT_SIGNATURES:
            raise ValueError(
                'El archivo adjunto debe ser una imagen (.png, .jpg) o un PDF.'
            )

        content = upload.read()

        if not content:
            raise ValueError('El archivo adjunto está vacío.')

        if len(content) > MAX_DOCUMENT_SIZE:
            raise ValueError(
                'El archivo adjunto no puede superar los 10 MB.'
            )

        signatures = TICKET_ATTACHMENT_SIGNATURES[extension]

        if not any(content.startswith(signature) for signature in signatures):
            raise ValueError(
                'El archivo adjunto no es una imagen ni un PDF válido. '
                'Verifique que no le hayan cambiado la extensión.'
            )

        return base64.b64encode(content), filename

    def _es_imagen(self, content, extension):
        """La firma del archivo coincide con lo que dice la extensión.

        Se mira el contenido y no el nombre porque el nombre lo elige quien
        sube: cualquier cosa se puede renombrar a .jpg.
        """
        if extension == '.png':
            return content.startswith(b'\x89PNG\r\n\x1a\n')

        if extension in ('.jpg', '.jpeg'):
            return content.startswith(b'\xff\xd8\xff')

        if extension == '.webp':
            # WebP es un contenedor RIFF: la marca propia está en el byte 8.
            return content[:4] == b'RIFF' and content[8:12] == b'WEBP'

        return False

    def _read_purchase_photos(self):
        """Lee y valida las fotos de una solicitud de compra.

        Devuelve una lista de (contenido_base64, nombre, mimetype). Son
        opcionales: un pedido con el link de la tienda y una buena
        descripción se entiende igual.
        """
        uploads = [
            upload
            for upload in request.httprequest.files.getlist('photos')
            if upload and upload.filename
        ]

        if not uploads:
            return []

        if len(uploads) > MAX_PURCHASE_PHOTOS:
            raise ValueError(
                'Se pueden subir hasta %s fotos por solicitud.'
                % MAX_PURCHASE_PHOTOS
            )

        photos = []

        for upload in uploads:
            filename = os.path.basename(
                upload.filename.replace('\\', '/')
            ).strip()

            extension = os.path.splitext(filename)[1].lower()

            if extension not in PURCHASE_PHOTO_EXTENSIONS:
                raise ValueError(
                    'Las fotos tienen que ser imágenes '
                    '(.png, .jpg o .webp). «%s» no lo es.' % filename
                )

            content = upload.read()

            if not content:
                raise ValueError('La foto «%s» está vacía.' % filename)

            if len(content) > MAX_DOCUMENT_SIZE:
                raise ValueError(
                    'La foto «%s» supera los 10 MB. Subí una más liviana.'
                    % filename
                )

            if not self._es_imagen(content, extension):
                raise ValueError(
                    '«%s» no es una imagen válida. Verificá que no le hayan '
                    'cambiado la extensión.' % filename
                )

            # Se guarda ya achicada y no solo al mandar el correo porque el
            # adjunto es el mismo objeto en los dos lados: guardar el
            # original de 12 MB significa mandarlo de 12 MB.
            photos.append((
                request.env['purchase.internal.request'].sudo()._shrink_photo(
                    base64.b64encode(content), filename
                ),
                filename,
                PURCHASE_PHOTO_MIMETYPES[extension],
            ))

        return photos

    def _it_portal_catalog(self):
        """Opciones del formulario de IT.

        El equipamiento sale de una lista fija en castellano llano; solo el
        software y las licencias salen del catálogo, porque ahí el empleado sí
        sabe qué producto necesita por su nombre.

        Si el responsable todavía no marcó ninguna licencia como «se puede
        pedir desde el portal», se muestran todas: es preferible una lista
        larga a un formulario sin opciones.
        """
        catalog = request.env['it.catalog'].sudo()

        # Lo de uso interno nunca se ofrece: no se le entrega a nadie.
        no_fisico = [('tracking', '=', 'none'), ('usage', '=', 'user')]

        curated = catalog.search_count(
            no_fisico + [('available_in_portal', '=', True)]
        )
        base = [('available_in_portal', '=', True)] if curated else []

        teams = request.env['it.team'].sudo().search(
            [], order='sequence asc, name asc')

        return {
            'it_equipment_groups': IT_EQUIPMENT_GROUPS,
            'it_software': catalog.search(
                base + no_fisico, order='name asc'),
            'it_teams': teams,
            # Para qué opciones sirve cada grupo. Vacío = para todas.
            'it_team_request_types': {
                team.id: ' '.join(self._team_request_types(team))
                for team in teams
            },
        }

    def _team_request_types(self, team):
        """Opciones del portal en las que se puede elegir este grupo."""
        return TEAM_CODE_REQUEST_TYPES.get((team.code or '').strip().upper(), ())

    def _it_category_for(self, request_type):
        """Categoría IT mapeada a la opción elegida en el portal."""
        if not request_type:
            return False

        return request.env['it.category'].sudo().search(
            [('portal_request_type', '=', request_type)],
            order='complete_name asc',
            limit=1,
        )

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

        # Token de un solo uso: cada formulario tiene el suyo
        form_token = ''
        values = {
            'work_areas': work_areas,
            'license_types': license_types,
            'today': today_string,
            'section': section,
            'success_message': success_message,
            'error_message': error_message,
            'request_types': [],
            'it_equipment_groups': [],
            'it_software': [],
            'it_teams': [],
            'max_purchase_photos': MAX_PURCHASE_PHOTOS,
            'max_purchase_lines': MAX_PURCHASE_LINES,
            'purchase_destinations': DESTINATIONS,
            'purchase_types': PURCHASE_TYPES,
        }

        if section == 'rrhh':
            form_token = str(uuid.uuid4())
            request.session['sebigus_license_form_token'] = form_token

            # Los tipos de solicitud los administra RRHH desde el backend:
            # sumar «Certificado de haberes» no debería tocar este código.
            values['request_types'] = request.env['hr.request.type'].sudo().search(
                [('active', '=', True), ('available_in_portal', '=', True)],
                order='sequence asc, name asc',
            )

        elif section == 'it':
            form_token = str(uuid.uuid4())
            request.session['sebigus_ticket_form_token'] = form_token
            values.update(self._it_portal_catalog())

        elif section == 'compras':
            form_token = str(uuid.uuid4())
            request.session['sebigus_purchase_form_token'] = form_token

        values['form_token'] = form_token

        return request.render('hr_enhancement.sebigus_internal', values)

    # =================================================================
    # Equipos que tiene un empleado (para el formulario de IT)
    # =================================================================
    @http.route('/sebigus/it/assets', type='http', auth='public', website=True, methods=['GET'], csrf=False)
    def sebigus_it_assets(self, employee_id='', **kwargs):
        """Devuelve el equipamiento en poder de un empleado.

        Sirve para que quien reporta una falla elija «mi notebook» de una
        lista en vez de describirla con palabras.
        """
        if not self._portal_session_is_valid():
            return self._json_response(
                {'success': False, 'items': []}, status=403
            )

        try:
            employee_id = int(employee_id or 0)
        except (TypeError, ValueError):
            employee_id = 0

        if not employee_id:
            return self._json_response({'success': True, 'items': []})

        items = []

        for assignment in self._employee_assignments(employee_id):
            asset = assignment.asset_id

            items.append({
                'id': assignment.id,
                # Lo que va a granel —un teclado, un cargador— no tiene ficha
                # por unidad: se lo nombra por el artículo del catálogo.
                'name': (
                    asset.hostname
                    or asset.name
                    or assignment.catalog_id.name
                    or assignment.name
                ),
                'catalog': assignment.catalog_id.name or '',
                'serial': asset.serial_number or '',
                'state': ASSIGNMENT_STATE_LABELS.get(assignment.state, ''),
            })

        return self._json_response({'success': True, 'items': items})

    def _employee_assignments(self, employee_id):
        """Lo que una persona tiene asignado, sea equipo o no.

        Se listan asignaciones y no equipos (it.asset) por dos motivos:

        - Lo que se rastrea solo por cantidad —un teclado, un cargador, un
          cable— no tiene ficha por unidad, así que la asignación no lleva
          asset_id. Buscando equipos, eso no aparecía nunca.
        - it.asset.employee_id es un campo espejo: un related almacenado
          sobre la asignación vigente, que queda vacío si la asignación se
          cargó por importación o se editó por fuera del formulario.

        Se suma lo que esté a nombre del usuario de esa persona: algunas
        asignaciones cargaron el usuario y dejaron el empleado en blanco.
        """
        Assignment = request.env['it.assignment'].sudo()

        if not employee_id:
            return Assignment.browse()

        employee = request.env['hr.employee'].sudo().browse(
            employee_id
        ).exists()

        if not employee:
            return Assignment.browse()

        domain = [('state', 'in', PORTAL_ASSIGNMENT_STATES)]

        if employee.user_id:
            domain += [
                '|',
                ('employee_id', '=', employee.id),
                ('user_id', '=', employee.user_id.id),
            ]
        else:
            domain += [('employee_id', '=', employee.id)]

        assignments = Assignment.search(domain)

        # Y lo que el campo espejo sí tenga al día, por si alguna asignación
        # quedó fuera del criterio de arriba.
        espejo = request.env['it.asset'].sudo().search(
            [('employee_id', '=', employee.id)]
        ).mapped('current_assignment_id')

        assignments |= espejo.filtered(
            lambda a: a.state in PORTAL_ASSIGNMENT_STATES
        )

        # Primero lo entregado, después lo que quedó a medio confirmar, y
        # dentro de cada grupo por nombre: lo más probable arriba.
        orden = {'active': 0, 'reserved': 1, 'draft': 2}

        return assignments.sorted(
            lambda a: (
                orden.get(a.state, 9),
                (a.asset_id.hostname or a.asset_id.name
                 or a.catalog_id.name or '').lower(),
            )
        )

    def _json_response(self, payload, status=200):
        """Respuesta JSON para las llamadas del portal.

        El código se escribe sobre la respuesta ya construida: en Odoo 15
        make_response() solo acepta data, headers y cookies, y pasarle
        `status` levanta un TypeError que llega al navegador como un 500.
        """
        response = request.make_response(
            json.dumps(payload, ensure_ascii=False),
            headers=[
                ('Content-Type', 'application/json; charset=utf-8'),
                ('Cache-Control', 'no-store'),
            ],
        )

        response.status_code = status

        return response

    # =================================================================
    # Autocompletado de empleados
    # =================================================================
    @http.route('/sebigus/employees/search', type='http', auth='public', website=True, methods=['GET'], csrf=False)
    def sebigus_employee_search(self, term='', **kwargs):
        # Solo permitir búsquedas con la sesión del portal activa
        if not self._portal_session_is_valid():
            return self._json_response(
                {
                    'success': False,
                    'message': 'Sesión vencida.',
                    'items': [],
                },
                status=403,
            )

        term = (term or '').strip()
        if len(term) < 2:
            return self._json_response({'success': True, 'items': []})

        employees = request.env['hr.employee'].sudo().search(
            PORTAL_EMPLOYEE_DOMAIN + [('name', 'ilike', term)],
            limit=10, order='name asc')
        items = []

        for employee in employees:
            work_area = employee.work_area_id
            items.append({
                'id': employee.id,
                'name': employee.name or '',
                'work_area_id': work_area.id if work_area else False,
                'work_area_name': work_area.name if work_area else '',
                'job_title': employee.job_title or '',
                # Se mira el área de la ficha, no la que elige en el
                # formulario: esa la puede cambiar a mano.
                'can_manage_staff': bool(work_area.portal_can_manage_staff),
            })

        return self._json_response({'success': True, 'items': items})

    # =================================================================
    # Autocompletado de productos (compras de insumos)
    # =================================================================
    @http.route('/sebigus/products/search', type='http', auth='public', website=True, methods=['GET'], csrf=False)
    def sebigus_product_search(self, term='', **kwargs):
        """Productos del catálogo para el formulario de compras.

        Se usa `name_search` y no un search a mano porque devuelve el
        nombre como lo muestra Odoo —con la referencia interna adelante—,
        que es como los reconoce quien compra.

        El dominio lo arma el modelo, que es el mismo que después valida
        el envío: si acá se filtrara distinto, el portal ofrecería insumos
        que al enviar rechaza.
        """
        if not self._portal_session_is_valid():
            return self._json_response(
                {'success': False, 'items': []}, status=403
            )

        term = (term or '').strip()

        if len(term) < 2:
            return self._json_response({'success': True, 'items': []})

        # Odoo 19: el filtro se pasa como `domain` (antes `args`).
        resultados = request.env['product.product'].sudo().name_search(
            name=term,
            domain=self._insumo_domain(),
            limit=10,
        )

        return self._json_response({
            'success': True,
            'items': [
                {'id': product_id, 'name': nombre}
                for product_id, nombre in resultados
            ],
        })

    # =================================================================
    # Alta del ticket de IT
    # =================================================================
    @http.route('/sebigus-internal/ticket/create', type='http', auth='public', website=True, methods=['POST'], csrf=True)
    def sebigus_create_ticket(self, **post):
        if not self._portal_session_is_valid():
            self._clear_portal_session()

            return request.redirect('/sebigus_portal')

        # Token de un solo uso: doble clic, F5 o el botón «atrás» no
        # generan un segundo ticket.
        expected_token = request.session.get('sebigus_ticket_form_token')
        posted_token = post.get('form_token') or ''

        if not expected_token or posted_token != expected_token:
            return request.redirect('/sebigus-internal/inicio')

        request.session.pop('sebigus_ticket_form_token', None)

        try:
            ticket = self._build_portal_ticket(post)

            request.session['sebigus_license_success'] = (
                'Tu solicitud quedó registrada con el número %s. '
                'IT ya la está viendo.' % ticket.name
            )
        except (ValueError, ValidationError, UserError) as error:
            request.env.cr.rollback()
            request.session['sebigus_license_error'] = (
                getattr(error, 'name', None) or str(error)
            )

            return request.redirect('/sebigus-internal/it')
        except Exception:
            request.env.cr.rollback()
            _logger.exception(
                'Error creando el ticket de IT desde el portal interno.'
            )
            request.session['sebigus_license_error'] = (
                'No se pudo registrar la solicitud. Intente nuevamente o '
                'comuníquese con IT.'
            )

            return request.redirect('/sebigus-internal/it')

        return request.redirect('/sebigus-internal/inicio')

    def _build_portal_ticket(self, post):
        """Traduce el formulario del portal a un it.ticket."""
        request_type = post.get('request_type') or ''

        if request_type not in IT_REQUEST_TYPES:
            raise ValueError('Elegí qué necesitás de la lista.')

        config = IT_REQUEST_TYPES[request_type]

        subject = (post.get('subject') or '').strip()
        if not subject:
            raise ValueError(
                'Escribí en una línea qué te pasa o qué necesitás.'
            )

        employee = self._resolve_portal_employee(post)

        # El navegador ya esconde estas opciones para quien no corresponde;
        # esto ataja el envío armado a mano.
        if (request_type in STAFF_REQUEST_TYPES
                and not employee.work_area_id.portal_can_manage_staff):
            raise ValueError(
                'Las altas y bajas de personal las pide RRHH. Si necesitás '
                'una, escribiles y ellos abren el pedido.'
            )

        description = self._compose_description(post, request_type)

        values = {
            'subject': subject[:200],
            'description': description,
            'type': config['ticket_type'],
            'requester_employee_id': employee.id,
            'requester_user_id': employee.user_id.id if employee.user_id else False,
            'impact': config['impact'],
            'urgency': config['urgency'],
        }

        # Impacto y urgencia solo se preguntan donde tiene sentido.
        if config['ask_severity']:
            impact = post.get('impact')
            urgency = post.get('urgency')

            if impact in VALID_IMPACT:
                values['impact'] = impact
            if urgency in VALID_URGENCY:
                values['urgency'] = urgency

        category = self._it_category_for(request_type)
        if category:
            values['category_id'] = category.id

        work_area = self._resolve_work_area(post)
        if work_area:
            values['location'] = work_area.name

        self._apply_request_specifics(values, post, request_type)

        # Como SUPERUSER: el visitante del portal es el usuario público y no
        # tiene permiso para crear tickets ni para leer el catálogo.
        ticket = request.env['it.ticket'].with_user(SUPERUSER_ID).with_context(
            mail_notify_force_send=False,
            it_defer_team_notification=True,
        ).create(values)

        self._apply_chosen_team(ticket, post)
        self._attach_portal_file(ticket)

        # El correo de aviso se suma como seguidor: así recibe los mismos
        # avisos que cualquier seguidor cuando IT toma el ticket o cambia
        # de estado, sin necesidad de mandar mails a mano.
        notify_email = (post.get('notify_email') or '').strip()

        if notify_email:
            ticket.with_user(SUPERUSER_ID).write(
                {'requester_email': notify_email})
            ticket.with_user(SUPERUSER_ID).subscribe_notify_email(
                notify_email, employee.name)

        # Recién ahora: con el grupo ya definido, el aviso llega a quien
        # corresponde y no al que había elegido el ruteo automático.
        ticket.with_context(
            it_defer_team_notification=False
        )._notify_team_of_new_ticket()

        return ticket

    def _apply_chosen_team(self, ticket, post):
        """Respeta el grupo que eligió el empleado.

        Se asigna después de crear y no en los valores: it.ticket.team_id se
        calcula desde la categoría, y si van los dos en el mismo create el
        ruteo automático le pisa la elección. Un write posterior sobre
        team_id solo no vuelve a disparar ese cálculo, que depende de
        category_id.
        """
        team = self._resolve_portal_team(post)

        if team and ticket.team_id != team:
            ticket.with_user(SUPERUSER_ID).team_id = team.id

    def _resolve_portal_team(self, post):
        """Grupo elegido en el formulario. Vacío = que lo decida IT."""
        try:
            team_id = int(post.get('team_id') or 0)
        except (TypeError, ValueError):
            return False

        if not team_id:
            return False

        team = request.env['it.team'].sudo().search(
            [('id', '=', team_id)], limit=1
        )

        if not team:
            raise ValueError(
                'El grupo que elegiste ya no existe. Volvé a elegir de la '
                'lista o dejá que lo decida IT.'
            )

        # El navegador ya esconde los grupos que no aplican; esto ataja el
        # envío armado a mano y el caso de cambiar la opción después de
        # haber elegido grupo.
        permitidas = self._team_request_types(team)

        if permitidas and (post.get('request_type') or '') not in permitidas:
            raise ValueError(
                'El grupo «%s» no atiende ese tipo de pedido. Elegí otro o '
                'dejá que lo decida IT.' % team.name
            )

        return team

    def _resolve_portal_employee(self, post):
        """El empleado es obligatorio: sin él el ticket no tiene dueño."""
        try:
            employee_id = int(post.get('employee_id') or 0)
        except (TypeError, ValueError):
            employee_id = 0

        if not employee_id:
            raise ValueError(
                'Elegí tu nombre de la lista que aparece al escribir.'
            )

        employee = request.env['hr.employee'].sudo().search(
            PORTAL_EMPLOYEE_DOMAIN + [('id', '=', employee_id)], limit=1
        )

        if not employee:
            raise ValueError(
                'El empleado seleccionado no está habilitado para usar el '
                'portal. Comunicate con RRHH.'
            )

        return employee

    def _format_portal_date(self, valor):
        """La fecha del formulario, escrita como se lee acá.

        El navegador manda siempre 2026-08-31; en el ticket va 31/08/2026,
        que es como la lee quien lo abre.
        """
        valor = (valor or '').strip()

        if not valor:
            return ''

        try:
            return fields.Date.to_date(valor).strftime('%d/%m/%Y')
        except (TypeError, ValueError):
            # Si no parsea se escribe tal cual: es preferible un formato
            # raro a perder el dato.
            return valor

    def _resolve_staff_person(self, post, request_type):
        """Quién entra o quién se va.

        En la baja la persona ya existe en Odoo, así que se elige de la
        lista y se toma el nombre de su ficha: escribirlo a mano abre la
        puerta a que IT busque a alguien que no encuentra por una letra.
        En el alta todavía no existe y el nombre va como texto.
        """
        if request_type == 'offboarding':
            try:
                employee_id = int(post.get('person_employee_id') or 0)
            except (TypeError, ValueError):
                employee_id = 0

            if not employee_id:
                raise ValueError(
                    'Elegí de la lista al empleado que se da de baja.'
                )

            employee = request.env['hr.employee'].sudo().search(
                PORTAL_EMPLOYEE_DOMAIN + [('id', '=', employee_id)], limit=1
            )

            if not employee:
                raise ValueError(
                    'El empleado que elegiste no existe o ya está inactivo.'
                )

            return employee.name

        return (post.get('person_name') or '').strip()

    def _resolve_work_area(self, post, campo='work_area_id'):
        """El área elegida en un desplegable del formulario.

        `campo` existe porque el alta y la baja preguntan por el área de otra
        persona, no por la de quien completa: son dos desplegables distintos
        en el mismo envío.
        """
        try:
            work_area_id = int(post.get(campo) or 0)
        except (TypeError, ValueError):
            return False

        if not work_area_id:
            return False

        return request.env['hr.work.area'].sudo().search(
            [('id', '=', work_area_id), ('active', '=', True)], limit=1
        )

    def _apply_request_specifics(self, values, post, request_type):
        """Agrega al ticket lo propio de cada tipo de pedido.

        La cantidad siempre es 1: si alguien necesita dos monitores lo aclara
        en el detalle y lo confirma IT al momento de entregar. Preguntarla en
        el portal solo agrega un campo que casi nadie toca.
        """
        if request_type == 'equipment':
            # Solo se valida que haya pedido algo. No se cargan líneas: el
            # empleado pidió «un mouse» y cuál se le entrega lo decide IT.
            self._resolve_equipment_request(post)
            return

        if request_type == 'software':
            catalogs, _other = self._resolve_software_request(post)

            if catalogs:
                # El ticket tiene un solo catálogo de cabecera: va el primero
                # y el resto queda en las líneas, que es donde se ve todo.
                values['catalog_id'] = catalogs[0].id
                # Las líneas son lo que después deja al técnico pulsar
                # «Reservar lo solicitado» sin cargar nada a mano.
                values['line_ids'] = [
                    (0, 0, {'catalog_id': catalog.id, 'quantity': 1})
                    for catalog in catalogs
                ]
            return

        if request_type in ('malfunction', 'return'):
            assignment = self._resolve_employee_assignment(post)

            if assignment:
                # El equipo solo se puede apuntar cuando existe la ficha: lo
                # que va a granel no la tiene y queda identificado por el
                # artículo del catálogo y la referencia, que van en el detalle.
                if assignment.asset_id:
                    values['asset_id'] = assignment.asset_id.id

                values['catalog_id'] = assignment.catalog_id.id
            elif request_type == 'return':
                raise ValueError(
                    'Elegí cuál de tus equipos vas a devolver.'
                )

    def _resolve_equipment_request(self, post):
        """Tilde múltiple: se puede necesitar mouse y teclado a la vez.

        Devuelve las etiquetas legibles de lo marcado, para dejarlas escritas
        en el ticket tal como las eligió el empleado.
        """
        marcados = request.httprequest.form.getlist('equipment_items')
        other = (post.get('other_equipment') or '').strip()

        labels = [
            IT_EQUIPMENT_LABELS[code]
            for code in marcados
            if code in IT_EQUIPMENT_LABELS
        ]

        if not labels and not other:
            raise ValueError(
                'Marcá al menos una cosa de la lista, o escribí qué '
                'necesitás en «Otra cosa».'
            )

        return labels

    def _selected_catalogs(self, post):
        """Lo tildado en software y licencias, sin validar.

        Devuelve (catálogos, texto de «Otro», ids pedidos). Se usa también al
        armar la descripción, que corre antes de la validación: si acá se
        levantara una excepción, el error saldría en el lugar equivocado.
        """
        ids = set()

        for value in request.httprequest.form.getlist('catalog_items'):
            try:
                ids.add(int(value))
            except (TypeError, ValueError):
                continue

        catalogs = request.env['it.catalog'].sudo().browse()

        if ids:
            catalogs = request.env['it.catalog'].sudo().search([
                ('id', 'in', list(ids)),
                ('tracking', '=', 'none'),
                ('usage', '=', 'user'),
            ], order='name asc')

        return catalogs, (post.get('other_software') or '').strip(), ids

    def _resolve_software_request(self, post):
        """Tilde múltiple: se puede necesitar más de una licencia o acceso.

        Igual que en equipamiento, lo que no está en el catálogo se escribe
        en «Otro» y lo carga IT: no se crea un producto desde el portal.
        """
        catalogs, other, ids = self._selected_catalogs(post)

        if not catalogs and not other:
            raise ValueError(
                'Marcá al menos una cosa de la lista, o escribí qué '
                'necesitás en «Otro».'
            )

        if len(catalogs) != len(ids):
            raise ValueError(
                'Algo de lo que elegiste ya no está disponible en el '
                'catálogo. Volvé a elegir de la lista.'
            )

        return catalogs, other

    def _resolve_employee_assignment(self, post):
        """Solo se acepta algo que la persona realmente tenga asignado."""
        try:
            assignment_id = int(post.get('assignment_id') or 0)
        except (TypeError, ValueError):
            return False

        if not assignment_id:
            return False

        try:
            employee_id = int(post.get('employee_id') or 0)
        except (TypeError, ValueError):
            employee_id = 0

        # Se resuelve contra la misma lista que arma el desplegable: si acá
        # se usara otro criterio, el portal ofrecería equipos que después
        # rechaza al enviar.
        return self._employee_assignments(employee_id).filtered(
            lambda assignment: assignment.id == assignment_id
        )[:1]

    def _compose_description(self, post, request_type):
        """Arma la descripción con lo que el formulario preguntó aparte."""
        parts = []

        detail = (post.get('description') or '').strip()
        if detail:
            parts.append(detail)

        since = (post.get('since') or '').strip()
        if since:
            parts.append('Desde cuándo pasa: %s' % since)

        reason = (post.get('reason') or '').strip()
        if reason:
            parts.append('Motivo de la devolución: %s' % reason)

        if request_type in ('malfunction', 'return'):
            assignment = self._resolve_employee_assignment(post)

            # Cuando lo elegido va a granel no queda apuntado en el ticket
            # (no hay ficha de equipo): la referencia de la entrega es lo
            # único que le permite a IT saber de qué unidad se habla.
            if assignment and not assignment.asset_id:
                parts.append('Corresponde a la entrega %(ref)s (%(item)s)' % {
                    'ref': assignment.name,
                    'item': assignment.catalog_id.name or '',
                })

        if request_type == 'equipment':
            marcados = request.httprequest.form.getlist('equipment_items')

            labels = [
                IT_EQUIPMENT_LABELS[code]
                for code in marcados
                if code in IT_EQUIPMENT_LABELS
            ]

            if labels:
                parts.append('Pidió: %s' % ', '.join(labels))

            other_equipment = (post.get('other_equipment') or '').strip()
            if other_equipment:
                parts.append('Además pidió: %s' % other_equipment)

        if request_type == 'software':
            catalogs, other_software, _ids = self._selected_catalogs(post)

            if catalogs:
                parts.append('Pidió: %s' % ', '.join(catalogs.mapped('name')))

            if other_software:
                parts.append('Además pidió: %s' % other_software)

        if request_type == 'onboarding':
            # El alta viene con el pedido de equipamiento pegado: es el
            # mismo trámite y RRHH no tiene por qué abrir dos tickets.
            marcados = request.httprequest.form.getlist('equipment_items')

            labels = [
                IT_EQUIPMENT_LABELS[code]
                for code in marcados
                if code in IT_EQUIPMENT_LABELS
            ]

            if labels:
                parts.append('Hay que prepararle: %s' % ', '.join(labels))

            otro = (post.get('other_equipment') or '').strip()
            if otro:
                parts.append('Además: %s' % otro)

        if request_type in STAFF_REQUEST_TYPES:
            # Cada uno nombra lo suyo: en el alta la persona todavía no
            # existe y la fecha es la de ingreso; en la baja la persona sale
            # de la ficha de empleados y la fecha es el último día.
            etiquetas = STAFF_FIELD_LABELS[request_type]

            persona = self._resolve_staff_person(post, request_type)

            if persona:
                parts.append('%s: %s' % (etiquetas['person'], persona))

            puesto = (post.get('person_job') or '').strip()

            if puesto:
                parts.append('Puesto: %s' % puesto)

            fecha = self._format_portal_date(post.get('person_date'))

            if fecha:
                parts.append('%s: %s' % (etiquetas['date'], fecha))

            # El área llega como id del desplegable: se escribe el nombre,
            # que es lo que el técnico necesita leer en el ticket.
            area = self._resolve_work_area(post, campo='person_area')

            if area:
                parts.append('Área: %s' % area.name)

            equipamiento = (post.get('person_equipment') or '').strip()

            if equipamiento:
                parts.append('Qué hacer con el equipamiento: %s' % equipamiento)

        custom = (post.get('custom_type') or '').strip()
        if custom and request_type == 'other':
            parts.append('Tipo indicado por el solicitante: %s' % custom)

        return '\n\n'.join(parts)

    def _attach_portal_file(self, ticket):
        content, filename = self._read_ticket_attachment()

        if not content:
            return

        request.env['ir.attachment'].with_user(SUPERUSER_ID).create({
            'name': filename,
            'datas': content,
            'res_model': 'it.ticket',
            'res_id': ticket.id,
        })

        # Además del adjunto del chatter, en un campo del ticket: es lo
        # primero que mira el técnico y en el chatter queda enterrado entre
        # los mensajes.
        ticket.with_user(SUPERUSER_ID).write({
            'portal_attachment': content,
            'portal_attachment_name': filename,
        })

        ticket.with_user(SUPERUSER_ID).with_context(
            mail_notify_force_send=False
        ).message_post(
            # Markup: en Odoo 19 un str se escapa y el <b> saldría escrito.
            body=Markup('Se adjuntó <b>%s</b> desde el portal interno.') % filename,
            message_type='notification',
        )

    # =================================================================
    # Alta de solicitudes de RRHH
    # =================================================================
    #
    # Una sola puerta de entrada para las tres familias: licencia, horas
    # extra y las demás solicitudes. Cada una termina en su modelo, que es
    # donde tiene sentido que viva —una licencia justifica ausencias, las
    # horas extra suman horas—, pero el empleado ve un solo formulario y
    # RRHH recibe todo por el mismo circuito.
    @http.route([
        '/sebigus-internal/request/create',
        # La ruta vieja sigue viva: puede haber una pestaña abierta con el
        # formulario anterior, y ese envío no se puede perder.
        '/sebigus-internal/license/create',
    ], type='http', auth='public', website=True, methods=['POST'], csrf=True)
    def sebigus_create_hr_request(self, **post):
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

        # Sin familia es un formulario viejo, que solo sabía de licencias.
        familia = (post.get('request_family') or 'license').strip()

        creadores = {
            'license': self._portal_create_license,
            'overtime': self._portal_create_overtime,
            'request': self._portal_create_request,
        }

        try:
            if familia not in creadores:
                raise ValueError('Elegí qué tipo de solicitud querés hacer.')

            request.session['sebigus_license_success'] = creadores[familia](post)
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
                'Error creando una solicitud de RRHH desde el portal.'
            )
            request.session['sebigus_license_error'] = (
                'No se pudo registrar la solicitud. '
                'Intente nuevamente o comuníquese con RRHH.'
            )

            return request.redirect('/sebigus-internal/rrhh')

        return request.redirect('/sebigus-internal/inicio')

    def _portal_create_license(self, post):
        """Alta de una licencia desde el portal.

        Devuelve el mensaje de confirmación. Los errores salen como
        excepción y los traduce el despachador, que es el único que
        sabe a qué pantalla volver.
        """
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
                    PORTAL_EMPLOYEE_DOMAIN + [('id', '=', employee_id)],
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
            start_date = fields.Date.to_date(start_date_value)
            end_date = fields.Date.to_date(end_date_value)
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
            return ('La solicitud ya estaba registrada, no se generó '
                    'un duplicado.')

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

        return 'La solicitud de licencia fue enviada correctamente a RRHH.'

    # -----------------------------------------------------------------
    # Horas extra
    # -----------------------------------------------------------------
    def _portal_hour(self, value, etiqueta):
        """Convierte el «18:30» del navegador al float que usa el modelo."""
        value = (value or '').strip()

        if not value:
            raise ValueError('Indicá la %s.' % etiqueta)

        try:
            horas, minutos = value.split(':')
            resultado = int(horas) + int(minutos) / 60.0
        except (TypeError, ValueError):
            raise ValueError(
                'La %s no tiene un formato válido. Usá HH:MM.' % etiqueta
            )

        if not 0 <= resultado < 24:
            raise ValueError(
                'La %s tiene que estar entre 00:00 y 23:59.' % etiqueta
            )

        return resultado

    def _portal_create_overtime(self, post):
        """Alta de una solicitud de horas extra desde el portal.

        Acá el empleado no puede quedar suelto como en licencias: el modelo
        lo exige y las horas terminan en la liquidación de una persona
        concreta, así que hay que elegirlo de la lista.
        """
        employee = self._resolve_portal_employee(post)

        fecha_texto = (post.get('overtime_date') or '').strip()

        try:
            fecha = fields.Date.to_date(fecha_texto)
        except (TypeError, ValueError):
            fecha = False

        if not fecha:
            raise ValueError('Indicá qué día hiciste las horas extra.')

        if fecha > fields.Date.context_today(request.env.user):
            raise ValueError(
                'No se pueden cargar horas extra de un día que todavía no pasó.'
            )

        desde = self._portal_hour(post.get('time_start'), 'hora de inicio')
        hasta = self._portal_hour(post.get('time_end'), 'hora de finalización')

        if hasta <= desde:
            raise ValueError(
                'La hora de finalización tiene que ser posterior a la de '
                'inicio.'
            )

        justificacion = (post.get('justification') or '').strip()

        # El modelo pide cinco palabras: se avisa acá, con el formulario
        # todavía a la vista, en vez de dejar que reviente al crear.
        if len(justificacion.split()) < 5:
            raise ValueError(
                'Contá en una frase por qué hiciste las horas extra: hacen '
                'falta al menos cinco palabras.'
            )

        # Red de seguridad contra duplicados: mismo empleado, mismo día y
        # mismo horario cargados hace instantes.
        duplicado = request.env['hr.overtime.request'].sudo().search_count([
            ('employee_id', '=', employee.id),
            ('date', '=', fecha),
            ('time_start', '=', desde),
            ('time_end', '=', hasta),
            ('create_date', '>=', fields.Datetime.to_string(
                fields.Datetime.now() - timedelta(minutes=5)
            )),
        ])

        if duplicado:
            return ('La solicitud ya estaba registrada, no se generó '
                    'un duplicado.')

        overtime = request.env['hr.overtime.request'].with_user(
            SUPERUSER_ID
        ).create({
            'employee_id': employee.id,
            'date': fecha,
            'time_start': desde,
            'time_end': hasta,
            'task': (post.get('task') or '').strip(),
            'justification': justificacion,
        })

        overtime.with_context(
            mail_notify_force_send=False
        ).action_submit()

        return 'La solicitud de horas extra fue enviada correctamente a RRHH.'

    # -----------------------------------------------------------------
    # Resto de las solicitudes
    # -----------------------------------------------------------------
    def _portal_create_request(self, post):
        """Alta de una solicitud general: adelanto, constancia, cambio de datos."""
        username = (post.get('username') or '').strip()
        employee = False

        try:
            employee_id = int(post.get('employee_id') or 0)
        except (TypeError, ValueError):
            employee_id = 0

        if employee_id:
            employee = request.env['hr.employee'].sudo().search(
                PORTAL_EMPLOYEE_DOMAIN + [('id', '=', employee_id)], limit=1
            )

            if not employee:
                raise ValueError(
                    'El empleado seleccionado no existe o está inactivo.'
                )

        if not employee and not username:
            raise ValueError(
                'Debe seleccionar un empleado o escribir su nombre.'
            )

        try:
            type_id = int(post.get('request_type_id') or 0)
        except (TypeError, ValueError):
            type_id = 0

        request_type = request.env['hr.request.type'].sudo().search([
            ('id', '=', type_id),
            ('active', '=', True),
            ('available_in_portal', '=', True),
        ], limit=1)

        if not request_type:
            raise ValueError('Elegí qué tipo de solicitud querés hacer.')

        detalle = (post.get('request_notes') or '').strip()

        if not detalle:
            raise ValueError('Contá en el detalle qué necesitás.')

        importe = 0.0

        if request_type.requires_amount:
            try:
                importe = float((post.get('amount') or '0').replace(',', '.'))
            except (TypeError, ValueError):
                importe = 0.0

            if importe <= 0:
                raise ValueError(
                    '«%s» necesita que indiques un importe.' % request_type.name
                )

        document_content, document_filename = self._read_license_document()

        if request_type.requires_document and not document_content:
            raise ValueError(
                '«%s» necesita que adjuntes el comprobante.' % request_type.name
            )

        try:
            work_area_id = int(post.get('work_area_id') or 0)
        except (TypeError, ValueError):
            work_area_id = 0

        work_area = request.env['hr.work.area'].sudo().search([
            ('id', '=', work_area_id),
            ('active', '=', True),
        ], limit=1)

        # Red de seguridad contra duplicados: misma persona, mismo tipo y
        # mismo detalle cargados hace instantes.
        duplicado_domain = [
            ('request_type_id', '=', request_type.id),
            ('description', '=', detalle),
            ('create_date', '>=', fields.Datetime.to_string(
                fields.Datetime.now() - timedelta(minutes=5)
            )),
        ]

        if employee:
            duplicado_domain.append(('employee_id', '=', employee.id))
        else:
            duplicado_domain += [
                ('employee_id', '=', False),
                ('employee_name', '=ilike', username),
            ]

        if request.env['hr.request'].sudo().search_count(duplicado_domain):
            return ('La solicitud ya estaba registrada, no se generó '
                    'un duplicado.')

        vals = {
            'employee_id': employee.id if employee else False,
            'employee_name': employee.name if employee else username,
            'work_area_id': work_area.id if work_area else False,
            'request_type_id': request_type.id,
            'description': detalle,
            'amount': importe,
        }

        if document_content:
            vals['document'] = document_content
            vals['document_name'] = document_filename

        solicitud = request.env['hr.request'].with_user(
            SUPERUSER_ID
        ).create(vals)

        solicitud.with_context(
            mail_notify_force_send=False
        ).action_confirm()

        return 'La solicitud fue enviada correctamente a RRHH.'

    # =================================================================
    # Alta de solicitudes de compra
    # =================================================================
    #
    # Van por su propia ruta y a su propio modelo: no son un pedido a RRHH
    # ni un ticket de IT, y tampoco una orden de compra. Es el paso previo
    # —«necesito esto, lo vi acá»— que después Compras resuelve como quiera.
    @http.route('/sebigus-internal/purchase/create', type='http', auth='public', website=True, methods=['POST'], csrf=True)
    def sebigus_create_purchase_request(self, **post):
        if not self._portal_session_is_valid():
            self._clear_portal_session()

            return request.redirect('/sebigus_portal')

        # Token de un solo uso: doble clic, F5 o el botón «atrás» no
        # generan una segunda solicitud.
        expected_token = request.session.get('sebigus_purchase_form_token')
        posted_token = post.get('form_token') or ''

        if not expected_token or posted_token != expected_token:
            return request.redirect('/sebigus-internal/inicio')

        request.session.pop('sebigus_purchase_form_token', None)

        try:
            request.session['sebigus_license_success'] = (
                self._portal_create_purchase_request(post)
            )
        except (ValueError, ValidationError, UserError) as error:
            request.env.cr.rollback()
            request.session['sebigus_license_error'] = (
                getattr(error, 'name', None) or str(error)
            )

            return request.redirect('/sebigus-internal/compras')
        except Exception:
            request.env.cr.rollback()
            _logger.exception(
                'Error creando una solicitud de compra desde el portal.'
            )
            request.session['sebigus_license_error'] = (
                'No se pudo registrar la solicitud. Intente nuevamente o '
                'comuníquese con Compras.'
            )

            return request.redirect('/sebigus-internal/compras')

        return request.redirect('/sebigus-internal/inicio')

    def _read_purchase_lines(self, purchase_type):
        """Los ítems del pedido, tal como los cargó el empleado.

        Los campos viajan como listas paralelas —una entrada por fila del
        formulario— y por eso se recorren juntos. Las filas sin producto se
        descartan sin chistar: son las que alguien agregó y no llegó a
        completar.

        En una compra de insumos lo que manda es el id del catálogo, no el
        texto: el nombre lo pone Odoo. En una no productiva el producto no
        existe todavía y viaja como texto con su link.
        """
        form = request.httprequest.form

        nombres = form.getlist('item_name')
        cantidades = form.getlist('item_quantity')
        urls = form.getlist('item_url')
        productos = form.getlist('item_product_id')

        es_insumo = purchase_type == 'insumo'

        # De a un search para todos: el catálogo se consulta una vez y no
        # una por fila, y de paso se valida contra el mismo dominio que
        # ofrece el buscador.
        catalogo = self._resolve_purchase_products(productos) if es_insumo else {}

        lineas = []

        for indice, nombre in enumerate(nombres):
            nombre = (nombre or '').strip()

            producto = False

            if es_insumo:
                try:
                    producto = int(productos[indice])
                except (IndexError, TypeError, ValueError):
                    producto = False

                # Sin producto elegido la fila está incompleta, igual que
                # una fila sin texto en una compra no productiva.
                if not producto:
                    continue

                if producto not in catalogo:
                    raise ValueError(
                        'Uno de los insumos que elegiste ya no está '
                        'disponible en el catálogo. Volvé a elegirlo de '
                        'la lista.'
                    )

                # El nombre lo pone el catálogo: escribirlo a mano abre la
                # puerta a que Compras busque algo que no existe así.
                nombre = catalogo[producto]

            elif not nombre:
                continue

            try:
                cantidad = int(cantidades[indice])
            except (IndexError, TypeError, ValueError):
                cantidad = 1

            if cantidad <= 0:
                raise ValueError(
                    'La cantidad de «%s» tiene que ser mayor que cero.'
                    % nombre
                )

            # El link solo tiene sentido en una compra no productiva: un
            # del catálogo ya se sabe cuál es.
            url = '' if es_insumo else (
                urls[indice] if indice < len(urls) else ''
            ).strip()

            # Pegar el link de la barra del navegador a veces se lleva el
            # esquema puesto y a veces no. Sin él el href apunta a una ruta
            # del propio Odoo y el enlace del correo no lleva a ningún lado.
            if url and not url.lower().startswith(('http://', 'https://')):
                url = 'https://%s' % url

            lineas.append({
                'sequence': (indice + 1) * 10,
                'quantity': cantidad,
                'product_id': producto or False,
                'name': nombre[:200],
                'url': url[:500] or False,
            })

        if not lineas:
            raise ValueError(
                'Elegí al menos un insumo de la lista.' if es_insumo else
                'Cargá al menos un producto: cuántos son, qué es y, si lo '
                'tenés, el link de dónde lo viste.'
            )

        if len(lineas) > MAX_PURCHASE_LINES:
            raise ValueError(
                'Se pueden pedir hasta %s productos por solicitud. Si '
                'necesitás más, mandá una segunda.' % MAX_PURCHASE_LINES
            )

        return lineas

    def _read_expected_date(self, post):
        """Para cuándo lo necesita quien pide. Es opcional.

        No se acepta una fecha pasada: pedir algo para antes de ayer no
        dice nada, y casi siempre es un año mal tipeado.
        """
        valor = (post.get('expected_date') or '').strip()

        if not valor:
            return False

        try:
            fecha = fields.Date.to_date(valor)
        except (TypeError, ValueError):
            fecha = False

        if not fecha:
            raise ValueError('La fecha prevista no es válida.')

        if fecha < fields.Date.context_today(request.env.user):
            raise ValueError(
                'La fecha prevista no puede ser anterior a hoy.'
            )

        return fecha

    def _insumo_domain(self):
        """Qué insumos se pueden pedir. Lo decide el modelo, no el portal."""
        return request.env['purchase.internal.request'].sudo(
        )._insumo_product_domain()

    def _resolve_purchase_products(self, valores):
        """Los productos elegidos, contra el mismo catálogo que se ofrece.

        Devuelve {id: nombre}. Se resuelve contra el mismo dominio que usa
        el buscador: si acá se usara otro criterio, el portal ofrecería
        insumos que después rechaza al enviar.
        """
        ids = set()

        for valor in valores:
            try:
                ids.add(int(valor))
            except (TypeError, ValueError):
                continue

        if not ids:
            return {}

        productos = request.env['product.product'].sudo().search(
            self._insumo_domain() + [('id', 'in', list(ids))]
        )

        return {producto.id: producto.display_name for producto in productos}

    def _portal_create_purchase_request(self, post):
        """Alta de una solicitud de compra desde el portal.

        El empleado se elige de la lista y no se escribe a mano: Compras
        necesita saber a quién entregarle lo que compra y a qué área
        imputarlo, y un nombre suelto no alcanza para ninguna de las dos.
        """
        employee = self._resolve_portal_employee(post)

        asunto = (post.get('subject') or '').strip()

        if not asunto:
            raise ValueError(
                'Escribí en una línea de qué se trata el pedido.'
            )

        # El desplegable ya limita las opciones; esto ataja el envío armado
        # a mano y deja el valor por defecto si llegó algo raro.
        tipo = post.get('purchase_type') or 'no_productiva'

        if tipo not in dict(PURCHASE_TYPES):
            raise ValueError(
                'Elegí si es una compra no productiva o de insumos.'
            )

        destino = post.get('destination') or 'lavalle'

        if destino not in dict(DESTINATIONS):
            raise ValueError('Elegí a dónde tiene que ir lo que se compre.')

        # Todo lo que puede fallar se valida antes de crear: así el error
        # sale con el formulario todavía a la vista y sin haber dejado una
        # solicitud a medio cargar.
        lineas = self._read_purchase_lines(tipo)
        fotos = self._read_purchase_photos()
        prevista = self._read_expected_date(post)

        # El comentario es opcional: el pedido lo cargan los ítems.
        descripcion = (post.get('description') or '').strip()

        # Red de seguridad contra duplicados: mismo empleado y mismo asunto
        # cargados hace instantes.
        duplicado = request.env['purchase.internal.request'].sudo().search_count([
            ('employee_id', '=', employee.id),
            ('name', '=', asunto[:200]),
            ('create_date', '>=', fields.Datetime.to_string(
                fields.Datetime.now() - timedelta(minutes=5)
            )),
        ])

        if duplicado:
            return ('La solicitud ya estaba registrada, no se generó '
                    'un duplicado.')

        solicitud = request.env['purchase.internal.request'].with_user(
            SUPERUSER_ID
        ).create({
            'employee_id': employee.id,
            # El área sale de la ficha, no del formulario: es un campo
            # menos que completar y no se puede equivocar.
            'work_area_id': employee.work_area_id.id or False,
            'name': asunto[:200],
            'purchase_type': tipo,
            'destination': destino,
            'expected_date': prevista,
            'description': descripcion,
            'line_ids': [(0, 0, linea) for linea in lineas],
        })

        self._attach_purchase_photos(solicitud, fotos)

        solicitud.with_context(
            mail_notify_force_send=False
        ).action_confirm()

        return 'La solicitud de compra fue enviada correctamente a Compras.'

    def _attach_purchase_photos(self, solicitud, fotos):
        """Cuelga las fotos de la solicitud.

        Van como ir.attachment y no como un campo binario porque suelen ser
        varias, y quedan además en photo_ids para que Compras las vea en el
        formulario sin tener que bajarlas del chatter.
        """
        if not fotos:
            return

        adjuntos = request.env['ir.attachment'].with_user(SUPERUSER_ID).create([
            {
                'name': filename,
                'datas': content,
                'mimetype': mimetype,
                'res_model': 'purchase.internal.request',
                'res_id': solicitud.id,
            }
            for content, filename, mimetype in fotos
        ])

        solicitud.with_user(SUPERUSER_ID).write({
            'photo_ids': [(6, 0, adjuntos.ids)],
        })
