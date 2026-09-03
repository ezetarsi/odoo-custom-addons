# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError

import base64
import io
import re
import logging
import unicodedata

import xlsxwriter
from openpyxl import load_workbook

_logger = logging.getLogger(__name__)

XLSX_MIMETYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
TEMPLATE_FILENAME = 'plantilla_importacion_clientes.xlsx'
ERROR_FILENAME = 'errores_importacion_clientes.xlsx'

SHEET_DATA = 'Clientes'
SHEET_LISTS = 'Listas'
SHEET_HELP = 'Ayuda'

MAX_TEMPLATE_ROWS = 2000
MAX_HEADER_SEARCH_ROWS = 15
MAX_ERRORS_IN_MESSAGE = 20

DEFAULT_DELIVERY_NAME = 'Dirección de Entrega'

# Documentos que solo admiten dígitos: se limpian antes de guardar.
NUMERIC_DOC_TYPES = ('CUIT', 'CUIL', 'DNI')

COMPANY_TYPE_WORDS = ('EMPRESA', 'COMPANIA', 'COMPANY')
PERSON_TYPE_WORDS = ('INDIVIDUO', 'PERSONA', 'INDIVIDUAL')

# (clave, encabezado, ancho, grupo, obligatorio, ayuda)
COLUMNS = [
    ('name', 'NOMBRE', 34, 'cliente', True,
     'Razón social o nombre del cliente. Es el único dato obligatorio.'),
    ('company_type', 'TIPO', 14, 'cliente', False,
     'Empresa o Individuo. Si se deja vacío se crea como Empresa.'),
    ('doc_type', 'TIPO DOCUMENTO', 18, 'cliente', False,
     'CUIT, CUIL, DNI, etc. Si se deja vacío se usa CUIT.'),
    ('vat', 'NRO DOCUMENTO', 20, 'cliente', False,
     'Solo números, sin guiones. El CUIT debe tener 11 dígitos.'),
    ('afip_resp', 'RESPONSABILIDAD AFIP', 34, 'cliente', False,
     'Ej.: IVA Responsable Inscripto, Responsable Monotributo, Consumidor Final.'),
    ('email', 'EMAIL', 30, 'cliente', False, 'Correo principal del cliente.'),
    ('phone', 'TELEFONO', 18, 'cliente', False, 'Teléfono fijo.'),
    ('mobile', 'MOVIL', 18, 'cliente', False, 'Teléfono móvil.'),
    ('street', 'CALLE', 34, 'cliente', False, 'Domicilio fiscal: calle y número.'),
    ('street2', 'CALLE 2', 26, 'cliente', False, 'Piso, departamento, barrio.'),
    ('city', 'CIUDAD', 22, 'cliente', False, 'Localidad del domicilio fiscal.'),
    ('state', 'PROVINCIA', 24, 'cliente', False,
     'Debe coincidir con una provincia de la hoja "Listas".'),
    ('zip', 'CODIGO POSTAL', 14, 'cliente', False, 'Código postal del domicilio fiscal.'),
    ('country', 'PAIS', 18, 'cliente', False, 'Si se deja vacío se usa Argentina.'),
    ('d_name', 'ENTREGA NOMBRE', 30, 'entrega', False,
     'Nombre de la dirección de entrega. Si se deja vacío se usa "%s".' % DEFAULT_DELIVERY_NAME),
    ('d_street', 'ENTREGA CALLE', 34, 'entrega', False,
     'Calle y número de la entrega. Completar cualquier columna ENTREGA crea la dirección.'),
    ('d_street2', 'ENTREGA CALLE 2', 26, 'entrega', False, 'Piso, departamento, barrio.'),
    ('d_city', 'ENTREGA CIUDAD', 22, 'entrega', False, 'Localidad de la entrega.'),
    ('d_state', 'ENTREGA PROVINCIA', 24, 'entrega', False,
     'Debe coincidir con una provincia de la hoja "Listas".'),
    ('d_zip', 'ENTREGA CODIGO POSTAL', 18, 'entrega', False, 'Código postal de la entrega.'),
    ('d_country', 'ENTREGA PAIS', 18, 'entrega', False, 'Si se deja vacío se usa Argentina.'),
    ('d_email', 'ENTREGA EMAIL', 28, 'entrega', False, 'Correo de contacto de la entrega.'),
    ('d_phone', 'ENTREGA TELEFONO', 20, 'entrega', False, 'Teléfono de contacto de la entrega.'),
]

DELIVERY_KEYS = [col[0] for col in COLUMNS if col[3] == 'entrega']

EXAMPLE_ROW = {
    'name': 'JUGUETERIA EL SOL S.A.',
    'company_type': 'Empresa',
    'doc_type': 'CUIT',
    'vat': '30707777771',
    'afip_resp': 'IVA Responsable Inscripto',
    'email': 'compras@elsol.com.ar',
    'phone': '011 4555-1234',
    'mobile': '11 5555-1234',
    'street': 'Av. Rivadavia 1234',
    'street2': 'Piso 3 Of. B',
    'city': 'CABA',
    'state': 'Ciudad Autónoma de Buenos Aires',
    'zip': '1033',
    'country': 'Argentina',
    'd_name': 'Depósito Central',
    'd_street': 'Ruta 8 Km 45',
    'd_street2': 'Parque Industrial',
    'd_city': 'Pilar',
    'd_state': 'Buenos Aires',
    'd_zip': '1629',
    'd_country': 'Argentina',
    'd_email': 'recepcion@elsol.com.ar',
    'd_phone': '0230 44-1234',
}


def normalize_text(value):
    """Mayúsculas, sin acentos y sin espacios repetidos: para comparar encabezados y valores."""
    text = str(value if value is not None else '').strip().upper()
    text = unicodedata.normalize('NFKD', text)
    text = ''.join(char for char in text if not unicodedata.combining(char))
    return re.sub(r'\s+', ' ', text)


def cell_to_text(value):
    """openpyxl devuelve int/float en celdas numéricas: evita el '.0' en CUIT y códigos postales."""
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'SI' if value else ''
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


class ResPartnerImportWizard(models.TransientModel):
    _name = 'res.partner.import.wizard'
    _description = 'Wizard: Importar Clientes con Dirección de Entrega'

    state = fields.Selection(
        selection=[
            ('draft', 'Borrador'),
            ('done', 'Resultado'),
        ],
        string='Estado',
        default='draft',
        readonly=True,
    )
    file = fields.Binary(string='Archivo Excel')
    filename = fields.Char(string='Nombre del archivo')
    update_existing = fields.Boolean(
        string='Actualizar clientes existentes',
        default=True,
        help='Si el cliente ya existe (mismo número de documento, o mismo nombre cuando no se '
             'informa documento) se actualizan sus datos. Si se desmarca, esas filas se omiten.',
    )
    simulate = fields.Boolean(
        string='Solo validar',
        help='Procesa el archivo e informa los errores sin crear ni modificar clientes.',
    )
    result_message = fields.Text(string='Resultado', readonly=True)
    error_file = fields.Binary(string='Errores', readonly=True)
    error_filename = fields.Char(string='Nombre del archivo de errores', readonly=True)

    # ------------------------------------------------------------------
    # Plantilla
    # ------------------------------------------------------------------
    def _get_list_values(self):
        """Valores válidos que se ofrecen como desplegables en la plantilla."""
        country_ar = self.env.ref('base.ar', raise_if_not_found=False)

        doc_types = self.env['l10n_latam.identification.type'].search([
            '|',
            ('country_id', '=', country_ar.id if country_ar else False),
            ('country_id', '=', False),
        ])
        responsibilities = self.env['l10n_ar.afip.responsibility.type'].search([])
        states = self.env['res.country.state'].search(
            [('country_id', '=', country_ar.id)] if country_ar else [], order='name')
        countries = self.env['res.country'].search([], order='name')

        return [
            ('TIPO', ['Empresa', 'Individuo']),
            ('TIPO DOCUMENTO', [doc.name for doc in doc_types]),
            ('RESPONSABILIDAD AFIP', [resp.name for resp in responsibilities]),
            ('PROVINCIA', [state.name for state in states]),
            ('PAIS', [country.name for country in countries]),
        ]

    def _build_template(self):
        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output, {'in_memory': True})

        header_required = workbook.add_format({
            'bold': True, 'border': 1, 'align': 'center', 'valign': 'vcenter',
            'text_wrap': True, 'bg_color': '#F8CBAD', 'font_color': '#833C0C',
        })
        header_customer = workbook.add_format({
            'bold': True, 'border': 1, 'align': 'center', 'valign': 'vcenter',
            'text_wrap': True, 'bg_color': '#DDEBF7', 'font_color': '#1F4E79',
        })
        header_delivery = workbook.add_format({
            'bold': True, 'border': 1, 'align': 'center', 'valign': 'vcenter',
            'text_wrap': True, 'bg_color': '#E2EFDA', 'font_color': '#375623',
        })
        cell_format = workbook.add_format({'border': 1, 'align': 'left', 'valign': 'vcenter'})
        title_format = workbook.add_format({'bold': True, 'font_size': 12})
        bold_format = workbook.add_format({'bold': True})
        wrap_format = workbook.add_format({'text_wrap': True, 'valign': 'top'})

        # --- Hoja Listas: origen de los desplegables ---
        sheet_lists = workbook.add_worksheet(SHEET_LISTS)
        ranges = {}
        for index, (title, values) in enumerate(self._get_list_values()):
            letter = chr(ord('A') + index)
            sheet_lists.set_column(index, index, max(len(title) + 4, 30))
            sheet_lists.write(0, index, title, header_customer)
            for offset, value in enumerate(values):
                sheet_lists.write(offset + 1, index, value)
            if values:
                ranges[title] = "='%s'!$%s$2:$%s$%s" % (
                    SHEET_LISTS, letter, letter, len(values) + 1)

        # --- Hoja Clientes: donde se cargan los datos ---
        sheet = workbook.add_worksheet(SHEET_DATA)
        sheet.freeze_panes(1, 1)
        sheet.set_row(0, 32)

        validation_source = {
            'TIPO': ranges.get('TIPO'),
            'TIPO DOCUMENTO': ranges.get('TIPO DOCUMENTO'),
            'RESPONSABILIDAD AFIP': ranges.get('RESPONSABILIDAD AFIP'),
            'PROVINCIA': ranges.get('PROVINCIA'),
            'PAIS': ranges.get('PAIS'),
            'ENTREGA PROVINCIA': ranges.get('PROVINCIA'),
            'ENTREGA PAIS': ranges.get('PAIS'),
        }

        for index, (key, header, width, group, required, help_text) in enumerate(COLUMNS):
            if required:
                header_format = header_required
            elif group == 'entrega':
                header_format = header_delivery
            else:
                header_format = header_customer

            sheet.set_column(index, index, width, cell_format)
            sheet.write(0, index, header, header_format)
            sheet.write_comment(0, index, help_text, {'x_scale': 2.2, 'y_scale': 1.4})

            source = validation_source.get(header)
            if source:
                sheet.data_validation(1, index, MAX_TEMPLATE_ROWS, index, {
                    'validate': 'list',
                    'source': source,
                    'error_title': 'Valor no válido',
                    'error_message': 'Elegí un valor de la lista desplegable.',
                })

        # --- Hoja Ayuda: instrucciones y ejemplo ---
        sheet_help = workbook.add_worksheet(SHEET_HELP)
        sheet_help.set_column(0, 0, 26)
        sheet_help.set_column(1, 1, 14)
        sheet_help.set_column(2, 2, 70)
        sheet_help.set_column(3, 3, 34)
        sheet_help.write(0, 0, 'Cómo completar la plantilla', title_format)

        instructions = [
            'Cargá los datos en la hoja "%s", una fila por cliente. No cambies los encabezados.' % SHEET_DATA,
            'Solo NOMBRE es obligatorio: el resto de las columnas se pueden dejar vacías.',
            'Las columnas que empiezan con ENTREGA son la dirección de entrega del cliente.',
            'Si dejás todas las columnas ENTREGA vacías, el cliente se crea sin dirección de entrega.',
            'Las celdas con desplegable toman los valores de la hoja "%s".' % SHEET_LISTS,
            'El CUIT se carga solo con números (11 dígitos), sin guiones.',
            'Guardá el archivo en formato .xlsx y subilo desde Contactos > Importar Clientes.',
        ]
        for offset, text in enumerate(instructions):
            sheet_help.write(offset + 1, 0, u'• %s' % text, wrap_format)

        table_row = len(instructions) + 3
        for index, title in enumerate(['Columna', 'Obligatorio', 'Descripción', 'Ejemplo']):
            sheet_help.write(table_row, index, title, header_customer)

        for offset, (key, header, width, group, required, help_text) in enumerate(COLUMNS):
            row = table_row + 1 + offset
            sheet_help.write(row, 0, header, bold_format if required else None)
            sheet_help.write(row, 1, 'Sí' if required else 'No')
            sheet_help.write(row, 2, help_text, wrap_format)
            sheet_help.write(row, 3, EXAMPLE_ROW.get(key, ''))

        workbook.close()
        return output.getvalue()

    def action_download_template(self):
        self.ensure_one()
        attachment = self.env['ir.attachment'].create({
            'name': TEMPLATE_FILENAME,
            'type': 'binary',
            'datas': base64.b64encode(self._build_template()),
            'res_model': self._name,
            'res_id': self.id,
            'mimetype': XLSX_MIMETYPE,
        })
        return {
            'type': 'ir.actions.act_url',
            'url': '/web/content/%s?download=1' % attachment.id,
            'target': 'self',
        }

    # ------------------------------------------------------------------
    # Lectura del archivo
    # ------------------------------------------------------------------
    def _get_worksheet(self, workbook):
        for name in workbook.sheetnames:
            if normalize_text(name) == normalize_text(SHEET_DATA):
                return workbook[name]
        return workbook.active

    def _find_header(self, sheet):
        """Devuelve (fila_encabezado, {clave: columna}) buscando los encabezados de la plantilla."""
        keys_by_header = {normalize_text(col[1]): col[0] for col in COLUMNS}
        last_row = min(sheet.max_row or 1, MAX_HEADER_SEARCH_ROWS)

        for row in range(1, last_row + 1):
            columns = {}
            for col in range(1, (sheet.max_column or 1) + 1):
                key = keys_by_header.get(normalize_text(sheet.cell(row=row, column=col).value))
                if key and key not in columns:
                    columns[key] = col
            if 'name' in columns:
                return row, columns
        return False, {}

    def _read_rows(self):
        try:
            workbook = load_workbook(io.BytesIO(base64.b64decode(self.file)), data_only=True)
        except Exception as error:
            raise UserError(_(
                'No se pudo leer el archivo.\n'
                'Verificá que sea un .xlsx válido (si es un .xls antiguo, guardalo como .xlsx).\n\n'
                'Detalle técnico: %s'
            ) % error)

        sheet = self._get_worksheet(workbook)
        header_row, columns = self._find_header(sheet)
        if not header_row:
            raise UserError(_(
                'No se encontró la fila de encabezados en la hoja "%s".\n\n'
                'El archivo debe tener al menos la columna NOMBRE. Descargá la plantilla con el '
                'botón "Descargar Plantilla" y cargá los datos ahí.'
            ) % sheet.title)

        rows = []
        for row in range(header_row + 1, (sheet.max_row or header_row) + 1):
            values = {
                key: cell_to_text(sheet.cell(row=row, column=col).value)
                for key, col in columns.items()
            }
            if any(values.values()):
                rows.append((row, values))
        return rows

    # ------------------------------------------------------------------
    # Resolución de valores contra la base
    # ------------------------------------------------------------------
    def _resolve_country(self, value, cache):
        key = normalize_text(value)
        if not key:
            return self.env.ref('base.ar', raise_if_not_found=False) or self.env['res.country']
        if key not in cache:
            country = self.env['res.country'].search([
                '|', ('name', '=ilike', value.strip()), ('code', '=ilike', value.strip()),
            ], limit=1)
            if not country:
                raise UserError(_('No existe el país "%s".') % value)
            cache[key] = country
        return cache[key]

    def _resolve_state(self, value, country, cache):
        name = normalize_text(value)
        if not name:
            return self.env['res.country.state']
        key = (name, country.id if country else False)
        if key not in cache:
            domain = ['|', ('name', '=ilike', value.strip()), ('code', '=ilike', value.strip())]
            if country:
                domain = [('country_id', '=', country.id)] + domain
            state = self.env['res.country.state'].search(domain, limit=1)
            if not state:
                raise UserError(_('No existe la provincia "%s" en el país "%s".')
                                % (value, country.name if country else ''))
            cache[key] = state
        return cache[key]

    def _resolve_doc_type(self, value, cache):
        name = (value or '').strip() or 'CUIT'
        key = normalize_text(name)
        if key not in cache:
            doc_type = self.env['l10n_latam.identification.type'].search(
                [('name', '=ilike', name)], limit=1)
            if not doc_type:
                raise UserError(_('No existe el tipo de documento "%s".') % name)
            cache[key] = doc_type
        return cache[key]

    def _resolve_afip_responsibility(self, value, cache):
        key = normalize_text(value)
        if not key:
            return self.env['l10n_ar.afip.responsibility.type']
        if key not in cache:
            responsibility = self.env['l10n_ar.afip.responsibility.type'].search([
                '|', ('name', '=ilike', value.strip()), ('code', '=ilike', value.strip()),
            ], limit=1)
            if not responsibility:
                raise UserError(_('No existe la responsabilidad AFIP "%s".') % value)
            cache[key] = responsibility
        return cache[key]

    # ------------------------------------------------------------------
    # Importación
    # ------------------------------------------------------------------
    def _prepare_partner_values(self, row, caches):
        name = (row.get('name') or '').strip()
        if not name:
            raise UserError(_('Falta el NOMBRE del cliente.'))

        company_type = normalize_text(row.get('company_type'))
        if company_type and company_type not in COMPANY_TYPE_WORDS + PERSON_TYPE_WORDS:
            raise UserError(_('El TIPO "%s" no es válido: usá "Empresa" o "Individuo".')
                            % row.get('company_type'))
        is_company = company_type not in PERSON_TYPE_WORDS

        country = self._resolve_country(row.get('country'), caches['country'])
        state = self._resolve_state(row.get('state'), country, caches['state'])

        values = {
            'name': name,
            'is_company': is_company,
            'company_type': 'company' if is_company else 'person',
            'email': row.get('email') or False,
            'phone': row.get('phone') or False,
            'mobile': row.get('mobile') or False,
            'street': row.get('street') or False,
            'street2': row.get('street2') or False,
            'city': row.get('city') or False,
            'zip': row.get('zip') or False,
            'state_id': state.id if state else False,
            'country_id': country.id if country else False,
        }

        vat = (row.get('vat') or '').strip()
        if vat:
            doc_type = self._resolve_doc_type(row.get('doc_type'), caches['doc_type'])
            doc_name = normalize_text(doc_type.name)
            if doc_name in NUMERIC_DOC_TYPES:
                vat = ''.join(char for char in vat if char.isdigit())
            # res.partner.create() del módulo exige 11 dígitos: avisamos por fila, no cortamos todo.
            if doc_name == 'CUIT' and len(vat) != 11:
                raise UserError(_('El CUIT "%s" tiene %s dígitos y debe tener 11.')
                                % (row.get('vat'), len(vat)))
            values['l10n_latam_identification_type_id'] = doc_type.id
            values['vat'] = vat

        responsibility = self._resolve_afip_responsibility(row.get('afip_resp'), caches['afip_resp'])
        if responsibility:
            values['l10n_ar_afip_responsibility_type_id'] = responsibility.id

        return values

    def _prepare_delivery_values(self, row, caches):
        """Valores de la dirección de entrega, o False si la fila no trae ninguna columna ENTREGA."""
        if not any(row.get(key) for key in DELIVERY_KEYS):
            return False

        country = self._resolve_country(row.get('d_country'), caches['country'])
        state = self._resolve_state(row.get('d_state'), country, caches['state'])

        return {
            'name': (row.get('d_name') or '').strip() or DEFAULT_DELIVERY_NAME,
            'type': 'delivery',
            'email': row.get('d_email') or False,
            'phone': row.get('d_phone') or False,
            'street': row.get('d_street') or False,
            'street2': row.get('d_street2') or False,
            'city': row.get('d_city') or False,
            'zip': row.get('d_zip') or False,
            'state_id': state.id if state else False,
            'country_id': country.id if country else False,
        }

    def _find_partner(self, values):
        partner_model = self.env['res.partner'].with_context(active_test=False)
        if values.get('vat'):
            return partner_model.search([
                ('vat', '=', values['vat']),
                ('parent_id', '=', False),
            ], limit=1)
        return partner_model.search([
            ('name', '=ilike', values['name']),
            ('parent_id', '=', False),
            ('is_company', '=', values['is_company']),
        ], limit=1)

    def _find_delivery(self, partner, values):
        return self.env['res.partner'].with_context(active_test=False).search([
            ('parent_id', '=', partner.id),
            ('type', '=', 'delivery'),
            ('name', '=ilike', values['name']),
        ], limit=1)

    def _process_row(self, row, caches, counters):
        values = self._prepare_partner_values(row, caches)
        delivery_values = self._prepare_delivery_values(row, caches)
        partner = self._find_partner(values)

        if partner and not self.update_existing:
            counters['skipped'] += 1
            return

        if self.simulate:
            counters['updated' if partner else 'created'] += 1
            if delivery_values:
                counters['delivery'] += 1
            return

        if partner:
            partner.write(values)
            counters['updated'] += 1
        else:
            partner = self.env['res.partner'].create(dict(values, customer_rank=1))
            counters['created'] += 1

        if delivery_values:
            delivery = self._find_delivery(partner, delivery_values)
            if delivery:
                delivery.write(delivery_values)
            else:
                self.env['res.partner'].create(dict(delivery_values, parent_id=partner.id))
            counters['delivery'] += 1

    def action_import(self):
        self.ensure_one()
        if not self.file:
            raise UserError(_('Seleccioná el archivo Excel a importar.'))

        rows = self._read_rows()
        if not rows:
            raise UserError(_('El archivo no tiene filas con datos para importar.'))

        caches = {'country': {}, 'state': {}, 'doc_type': {}, 'afip_resp': {}}
        counters = {'created': 0, 'updated': 0, 'skipped': 0, 'delivery': 0}
        errors = []

        for line, row in rows:
            # Un savepoint por fila: un cliente con datos malos no cancela toda la importación.
            try:
                with self.env.cr.savepoint():
                    self._process_row(row, caches, counters)
            except (UserError, ValidationError) as error:
                self.env.clear()
                errors.append((line, row.get('name', ''),
                               error.args[0] if error.args else str(error)))
            except Exception as error:
                self.env.clear()
                _logger.exception('Error importando la fila %s del archivo de clientes', line)
                errors.append((line, row.get('name', ''), str(error)))

        return self._show_result(len(rows), counters, errors)

    # ------------------------------------------------------------------
    # Resultado
    # ------------------------------------------------------------------
    def _build_error_file(self, errors):
        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output, {'in_memory': True})
        sheet = workbook.add_worksheet('Errores')

        header_format = workbook.add_format({
            'bold': True, 'border': 1, 'align': 'center', 'valign': 'vcenter',
            'bg_color': '#F8CBAD', 'font_color': '#833C0C',
        })
        wrap_format = workbook.add_format({'border': 1, 'text_wrap': True, 'valign': 'top'})

        sheet.set_column(0, 0, 10)
        sheet.set_column(1, 1, 40)
        sheet.set_column(2, 2, 90)
        for index, title in enumerate(['FILA', 'NOMBRE', 'ERROR']):
            sheet.write(0, index, title, header_format)

        for offset, (line, name, message) in enumerate(errors):
            sheet.write(offset + 1, 0, line, wrap_format)
            sheet.write(offset + 1, 1, name, wrap_format)
            sheet.write(offset + 1, 2, message, wrap_format)

        workbook.close()
        return output.getvalue()

    def _result_action(self):
        return {
            'type': 'ir.actions.act_window',
            'name': _('Importar Clientes'),
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'view_id': self.env.ref('account_enhancement.view_res_partner_import_wizard_form').id,
            'target': 'new',
        }

    def _show_result(self, total, counters, errors):
        lines = []
        if self.simulate:
            lines.append(_('SIMULACIÓN: no se creó ni modificó ningún cliente.'))
            lines.append('')

        lines += [
            _('Filas leídas: %s') % total,
            _('Clientes creados: %s') % counters['created'],
            _('Clientes actualizados: %s') % counters['updated'],
            _('Direcciones de entrega creadas/actualizadas: %s') % counters['delivery'],
        ]
        if counters['skipped']:
            lines.append(_('Filas omitidas por cliente ya existente: %s') % counters['skipped'])
        lines.append(_('Filas con error: %s') % len(errors))

        if errors:
            lines.append('')
            lines.append(_('Detalle de los errores (el listado completo está en el archivo adjunto):'))
            for line, name, message in errors[:MAX_ERRORS_IN_MESSAGE]:
                lines.append(_('  Fila %s - %s: %s') % (line, name or _('sin nombre'), message))
            if len(errors) > MAX_ERRORS_IN_MESSAGE:
                lines.append(_('  ... y %s errores más.') % (len(errors) - MAX_ERRORS_IN_MESSAGE))

        self.write({
            'state': 'done',
            'result_message': '\n'.join(lines),
            'error_file': base64.b64encode(self._build_error_file(errors)) if errors else False,
            'error_filename': ERROR_FILENAME if errors else False,
        })
        return self._result_action()

    def action_back_to_draft(self):
        self.ensure_one()
        self.write({
            'state': 'draft',
            'file': False,
            'filename': False,
            'result_message': False,
            'error_file': False,
            'error_filename': False,
        })
        return self._result_action()
