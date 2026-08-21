# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError
import re, unicodedata, logging, base64, itertools
from io import BytesIO
from datetime import datetime
from odoo.tools.float_utils import float_compare
import zipfile

try:
    from pypdf import PdfReader
except Exception:
    PdfReader = None

try:
    import fitz  # PyMuPDF
except Exception:
    fitz = None

_logger = logging.getLogger(__name__)

def normalize_text(value):
    if not value:
        return ''

    value = str(value).strip().upper()
    value = unicodedata.normalize('NFKD', value)
    value = ''.join(c for c in value if not unicodedata.combining(c))
    value = re.sub(r'\s+', ' ', value)
    return value


# 'short_label' es el nombre del banco que se usa para renombrar el PDF
# que se adjunta a la factura: BANCO-XXXX dd.mm.aa.pdf
LIQUIDATION_PROVIDERS = {
    'afip_aduana': {
        'label': 'AFIP ADUANA',
        'short_label': 'AFIP',
        'aliases': ['AFIP ADUANA'],
        'parser': '_parse_afip_aduana',
    },
    'arca_aduana': {
        'label': 'ARCA ADUANA',
        'short_label': 'ARCA',
        'aliases': ['ARCA ADUANA'],
        'parser': '_parse_arca_aduana',
    },
    'allaria_descuento': {
        'label': 'ALLARIA DESCUENTO',
        'short_label': 'ALLARIA',
        'aliases': ['ALLARIA DESCUENTO', 'ALLARIA'],
        'parser': '_parse_allaria_descuento',
    },
    'bind_descuento': {
        'label': 'BIND DESCUENTO',
        'short_label': 'BIND',
        'aliases': ['BIND DESCUENTO', 'BANCO BIND', 'BIND'],
        'parser': '_parse_bind_descuento',
    },
    'credicoop_descuento': {
        'label': 'CREDICOOP DESCUENTO',
        'short_label': 'CREDICOOP',
        'aliases': ['CREDICOOP DESCUENTO', 'BANCO CREDICOOP', 'CREDICOOP'],
        'parser': '_parse_credicoop_descuento',
    },
    'itau_descuento': {
        'label': 'ITAU DESCUENTO',
        'short_label': 'ITAU',
        'aliases': ['ITAU DESCUENTO', 'ITAÚ DESCUENTO', 'ITAU', 'ITAÚ'],
        'parser': '_parse_itau_descuento',
    },
    'macro_descuento': {
        'label': 'MACRO DESCUENTO',
        'short_label': 'MACRO',
        'aliases': ['MACRO DESCUENTO', 'BANCO MACRO', 'MACRO'],
        'parser': '_parse_macro_descuento',
    },
    'nacion_descuento': {
        'label': 'NACION DESCUENTO',
        'short_label': 'NACION',
        'aliases': ['NACION DESCUENTO', 'NACIÓN DESCUENTO', 'BANCO NACION', 'BANCO NACIÓN'],
        'parser': '_parse_nacion_descuento',
    },
    'provincia_descuento': {
        'label': 'PROVINCIA DESCUENTO',
        'short_label': 'PROVINCIA',
        'aliases': ['PROVINCIA DESCUENTO', 'BANCO PROVINCIA'],
        'parser': '_parse_provincia_descuento',
    },
    'santander_descuento': {
        'label': 'SANTANDER DESCUENTO',
        'short_label': 'SANTANDER',
        'aliases': ['SANTANDER DESCUENTO', 'BANCO SANTANDER', 'SANTANDER'],
        'parser': '_parse_santander_descuento',
    },
    'supervielle_descuento': {
        'label': 'SUPERVIELLE DESCUENTO',
        'short_label': 'SUPERVIELLE',
        'aliases': ['SUPERVIELLE DESCUENTO', 'BANCO SUPERVIELLE', 'SUPERVIELLE'],
        'parser': '_parse_supervielle_descuento',
    },
}


LIQUIDATION_PROVIDER_SELECTION = [
    (key, data['label'])
    for key, data in LIQUIDATION_PROVIDERS.items()
]


# Alícuotas de IVA que puede traer una liquidación, con el nombre del
# impuesto de compra que le corresponde. El orden no importa: se elige
# la más cercana a la que declara el PDF.
KNOWN_VAT_RATES = [
    (10.5, 'IVA 10.5%'),
    (21.0, 'IVA 21%'),
    (27.0, 'IVA 27%'),
]

DEFAULT_VAT_TAX_NAME = 'IVA 10.5%'

# Hasta cuántas O.P. se combinan buscando el total de una factura. Con
# pocas órdenes se prueban todas las combinaciones posibles; pasado ese
# límite solo se busca la coincidencia directa, porque la cantidad de
# combinaciones crece de forma exponencial.
MAX_PAYMENT_GROUPS_FOR_FULL_SEARCH = 10

# Cuántas facturas se combinan buscando el total de una O.P. Es el caso
# inverso: varias liquidaciones que se pagaron con una sola orden.
MAX_MOVES_FOR_GROUPED_MATCH = 8

# Diferencia máxima que se acepta entre las facturas y la O.P. Por
# debajo de un peso se considera un redondeo del banco: se importa
# igual y se avisa. Cualquier diferencia mayor descarta la factura.
PAYMENT_MATCH_CENTS_TOLERANCE = 0.99


class ImportInvoiceSettlementWizard(models.TransientModel):
    _name = 'import.invoice.settlement.wizard'
    _description = 'Wizard: Importar Liquidación de Cheques Bancarios'

    partner_id = fields.Many2one('res.partner', string='Banco', required=True)
    company_id = fields.Many2one('res.company', string='Compañía a Facturar', required=True,default=lambda self: self.env.company)
    attachment_ids = fields.Many2many(
        comodel_name='ir.attachment',
        relation='import_invoice_settlement_ir_attachment_rel',
        column1='wizard_id',
        column2='attachment_id',
        string='Archivos PDF',
        required=True
    )
    journal_id = fields.Many2one('account.journal', string='Diario contable')
    liquidation_provider_code = fields.Selection(selection=LIQUIDATION_PROVIDER_SELECTION, string='Tipo de liquidación', readonly=True)
    liquidation_provider_found = fields.Boolean(string='Proveedor reconocido', readonly=True)
    account_payment_group_ids = fields.Many2many('account.payment.group', string='O. P.', help='Órdenes de pago contra las que se valida el total de la liquidación. Si el importe no coincide, la factura no se importa.')
    is_mav = fields.Boolean(string='MAV', help='Indica si la liquidación es de tipo MAV.')
    validate = fields.Boolean(string='Validar BIN', compute='_compute_validate')

    @api.depends('partner_id', 'company_id')
    def _compute_validate(self):
        for record in self:
            record.validate = False
            if record.partner_id and record.company_id:
                code, config = record._get_liquidation_provider_config(record.partner_id)
                if code == 'bind_descuento':
                    record.validate = True
    
    @api.onchange('partner_id', 'company_id')
    def _onchange_partner_id_company_id(self):
        for record in self:
            record.account_payment_group_ids = False
            if record.partner_id and record.company_id:
                domain = [
                    ('partner_id', '=', record.partner_id.id),
                    ('company_id', '=', record.company_id.id),
                    ('state', 'in', ['confirmed', 'posted']),
                ]

                return {
                    'domain': {
                        'account_payment_group_ids': domain,
                    }
                }
    
    def _get_liquidation_provider_config(self, partner):
        if not partner:
            return False, False

        partner_name = normalize_text(partner.name)

        if not partner_name:
            return False, False

        # Primera pasada: coincidencia exacta sobre todos los proveedores.
        # Se evalúa completa antes que la parcial para que un alias corto
        # de un proveedor anterior no gane sobre la coincidencia exacta
        # de uno posterior.
        for code, config in LIQUIDATION_PROVIDERS.items():
            for alias in config.get('aliases', []):
                if partner_name == normalize_text(alias):
                    return code, config

        # Segunda pasada: coincidencia por palabra completa.
        # El límite de palabra evita que "BINDER SA" matchee con "BIND",
        # y el orden por longitud hace que gane el alias más específico
        # ("BIND DESCUENTO" antes que "BIND").
        candidates = []

        for code, config in LIQUIDATION_PROVIDERS.items():
            for alias in config.get('aliases', []):
                alias_norm = normalize_text(alias)

                if not alias_norm:
                    continue

                if re.search(r'\b%s\b' % re.escape(alias_norm), partner_name):
                    candidates.append((len(alias_norm), code, config))

        if candidates:
            candidates.sort(key=lambda candidate: candidate[0], reverse=True)
            return candidates[0][1], candidates[0][2]

        return False, False

    @api.onchange('partner_id')
    def _onchange_partner_id(self):
        for record in self:
            code, config = record._get_liquidation_provider_config(record.partner_id)

            record.liquidation_provider_code = code or False
            record.liquidation_provider_found = bool(code)

            if record.partner_id and not code:
                return {
                    'warning': {
                        'title': _('Proveedor no configurado'),
                        'message': _(
                            'El proveedor seleccionado no está configurado '
                            'para importar liquidaciones PDF.'
                        )
                    }
                }

    #-----------------------------------
    #
    #       HELPERS
    #
    #-----------------------------------
    def _notify(self, message):
        """
        Acumula una advertencia para mostrarla al terminar la
        importación.

        La lista viaja en el contexto porque los recordsets de Odoo usan
        __slots__ y no aceptan atributos nuevos.
        """
        notifications = self.env.context.get('settlement_notifications')

        if notifications is None:
            _logger.warning(message)
            return

        notifications.append(message)

    def _amounts_match(self, left, right, tolerance=0.0):
        """
        Compara dos importes.

        Sin tolerancia usa el redondeo de la moneda. Con tolerancia
        acepta además una diferencia de centavos, para los redondeos
        que hace el banco al agrupar liquidaciones en un solo pago.
        """
        self.ensure_one()

        currency = self.company_id.currency_id

        if currency.compare_amounts(left, right) == 0:
            return True

        return bool(tolerance) and abs(left - right) <= tolerance

    def _find_matching_payment_groups(self, amount, used_ids=None,
                                      payment_groups=None, tolerance=0.0):
        """
        Busca la combinación de O.P. cuya suma dé el importe indicado.

        Primero prueba con una sola orden y, si ninguna cierra, sigue
        con las combinaciones de a dos, de a tres, etc. Así una factura
        se puede cancelar con dos O.P. que sumadas dan el total.

        Devuelve el recordset de la primera combinación que cierra, o
        uno vacío si ninguna llega al importe.
        """
        self.ensure_one()

        empty = self.env['account.payment.group']

        if payment_groups is None:
            payment_groups = self.account_payment_group_ids

        if used_ids:
            payment_groups = payment_groups.filtered(
                lambda payment_group: payment_group.id not in used_ids
            )

        if not payment_groups:
            return empty

        # Se leen los importes una sola vez: dentro del bucle de
        # combinaciones cada acceso al ORM se pagaría miles de veces.
        candidates = [
            (payment_group.id, payment_group.x_payments_amount or 0.0)
            for payment_group in payment_groups
        ]

        if len(candidates) <= MAX_PAYMENT_GROUPS_FOR_FULL_SEARCH:
            max_size = len(candidates)
        else:
            # Con muchas órdenes las combinaciones se disparan, así que
            # se busca solamente la coincidencia directa.
            max_size = 1

        for size in range(1, max_size + 1):
            for combination in itertools.combinations(candidates, size):
                total = sum(amount_ for _id, amount_ in combination)

                if self._amounts_match(total, amount, tolerance):
                    return payment_groups.browse(
                        [id_ for id_, _amount in combination]
                    )

        return empty

    def _get_vat_tax_for_amount(self, attachment, iva_amount=0.0,
                                base_amount=0.0, declared_rate=False,
                                default_tax_name=DEFAULT_VAT_TAX_NAME,
                                label=False):
        """
        Devuelve el impuesto de IVA que corresponde a la alícuota que
        declara el PDF.

        La factura se genera con esa alícuota, sin convertirla: si la
        liquidación vino al 21 %, la factura queda al 21 %. Cuando no es
        la esperada se avisa, para que el usuario la revise y la corrija
        si hace falta.

        La alícuota sale de ``declared_rate`` cuando el PDF la imprime
        (Nación y BIND la traen al lado del importe) y, si no, se
        calcula como iva_amount / base_amount.
        """
        self.ensure_one()

        default_tax = self._get_tax_by_name(default_tax_name)
        concept = label or _('IVA')

        if declared_rate:
            rate = round(declared_rate, 2)
        elif iva_amount and base_amount:
            rate = round(iva_amount / base_amount * 100, 2)
        else:
            return default_tax

        # Alícuota conocida más cercana. La tolerancia de medio punto
        # absorbe los redondeos del PDF: 75.641,41 sobre 720.394,40 da
        # 10,499997 %.
        closest = min(
            KNOWN_VAT_RATES,
            key=lambda known: abs(known[0] - rate),
        )

        if abs(closest[0] - rate) > 0.5:
            self._notify(_(
                '%s: el %s del PDF es del %.2f %%, que no coincide con '
                'ninguna alícuota conocida. La factura se creó con "%s". '
                'Revisala antes de confirmarla.'
            ) % (
                attachment.name,
                concept,
                rate,
                default_tax_name,
            ))
            return default_tax

        known_rate, tax_name = closest

        if tax_name == default_tax_name:
            return default_tax

        tax = self._get_tax_by_name(tax_name, required=False)

        if not tax:
            self._notify(_(
                '%s: el %s del PDF es del %.2f %% pero no existe el '
                'impuesto de compra "%s" en la compañía "%s". La factura '
                'se creó con "%s": corregila antes de confirmarla.'
            ) % (
                attachment.name,
                concept,
                rate,
                tax_name,
                self.company_id.display_name,
                default_tax_name,
            ))
            return default_tax

        self._notify(_(
            'Atención: en %s el %s es del %.2f %% y no del esperado '
            '("%s"). La factura se creó con "%s", tal como figura en el '
            'comprobante. Revisar y cambiar si no corresponde.'
        ) % (
            attachment.name,
            concept,
            known_rate,
            default_tax_name,
            tax.name,
        ))

        return tax

    def _parse_amount_mixed(self, value):
        if not value:
            return 0.0

        # Saca $, %, ARS, espacios y cualquier otro adorno.
        value = re.sub(r'[^\d,.\-]', '', str(value))

        # Caso Macro: 20,641,319.23
        if ',' in value and '.' in value and value.rfind('.') > value.rfind(','):
            value = value.replace(',', '')

        # Caso Argentina: 20.641.319,23
        elif ',' in value and '.' in value and value.rfind(',') > value.rfind('.'):
            value = value.replace('.', '').replace(',', '.')

        # Caso decimal con coma: 1234,56
        elif ',' in value:
            value = value.replace(',', '.')

        # Caso miles con punto y sin decimales: 2.000.000
        elif value.count('.') > 1:
            value = value.replace('.', '')

        try:
            return float(value)
        except Exception:
            return 0.0

    def _force_tax_amount(self, move, tax, amount):
        self.ensure_one()

        # Sin impuesto el filtro de abajo compararía False == False y
        # devolvería todas las líneas que NO son de impuesto, pisando
        # una línea común de la factura.
        if not tax or not amount:
            return

        tax_line = move.line_ids.filtered(
            lambda l: l.tax_line_id and l.tax_line_id.id == tax.id
        )

        if not tax_line:
            raise UserError(_(
                'No se encontró la línea de impuesto "%s" en la factura %s.'
            ) % (tax.name, move.display_name))

        if len(tax_line) > 1:
            tax_line = tax_line[0]

        amount = abs(amount)

        tax_line.with_context(check_move_validity=False).write({
            'debit': amount,
            'credit': 0.0,
            'amount_currency': amount,
        })

    def _get_tax_by_name(self, tax_name, required=True):
        # type_tax_use y active evitan levantar un impuesto de venta
        # o uno archivado que comparta el nombre.
        tax = self.env['account.tax'].search([
            ('name', '=ilike', tax_name),
            ('company_id', '=', self.company_id.id),
            ('type_tax_use', '=', 'purchase'),
            ('active', '=', True),
        ], limit=1)

        if not tax and required:
            raise UserError(_(
                'No se encontró el impuesto de compra "%s" '
                'para la compañía "%s".'
            ) % (tax_name, self.company_id.display_name))

        return tax
    
    def _get_credicoop_operation_date(self, text):
        """
        Busca específicamente la fecha de operación de Credicoop,
        evitando tomar la fecha del encabezado de la liquidación.
        """
        if not text:
            return False

        text_norm = normalize_text(text)

        date_pattern = r'\d{1,2}\s*[/-]\s*\d{1,2}\s*[/-]\s*\d{4}'

        # ---------------------------------------------------------
        # CASO 1:
        # FECHA: 13/07/2026
        # NRO. DE OPERACION: 263218082
        # ---------------------------------------------------------
        match = re.search(
            r'DATOS\s+DE\s+LA\s+OPERACION'
            r'.*?'
            r'FECHA\s*:?\s*'
            r'(' + date_pattern + r')',
            text_norm,
            re.IGNORECASE | re.DOTALL
        )

        if match:
            return re.sub(r'\s+', '', match.group(1))

        # ---------------------------------------------------------
        # CASO 2: pypdf invierte la posición
        #
        # 13/07/2026 FECHA:
        # 263218082
        # CO - COMPRA
        # ---------------------------------------------------------
        match = re.search(
            r'(' + date_pattern + r')'
            r'\s*FECHA\s*:?\s*'
            r'[0-9]{6,}\s*'
            r'CO\s*-\s*COMPRA',
            text_norm,
            re.IGNORECASE | re.DOTALL
        )

        if match:
            return re.sub(r'\s+', '', match.group(1))

        # ---------------------------------------------------------
        # CASO 3:
        # FECHA: 13/07/2026 263218082 CO - COMPRA
        # ---------------------------------------------------------
        match = re.search(
            r'FECHA\s*:?\s*'
            r'(' + date_pattern + r')'
            r'\s*[0-9]{6,}\s*'
            r'CO\s*-\s*COMPRA',
            text_norm,
            re.IGNORECASE | re.DOTALL
        )

        if match:
            return re.sub(r'\s+', '', match.group(1))

        # ---------------------------------------------------------
        # CASO 4:
        # Busca cualquier fecha dentro del bloque de operación.
        # ---------------------------------------------------------
        block_match = re.search(
            r'DATOS\s+DE\s+LA\s+OPERACION'
            r'(?P<block>.*?)'
            r'(?='
                r'RETENCIONES'
                r'|CHEQUES'
                r'|LIQUIDACION\s*-\s*DETALLE'
                r'|$'
            r')',
            text_norm,
            re.IGNORECASE | re.DOTALL
        )

        if block_match:
            dates = re.findall(
                date_pattern,
                block_match.group('block'),
                re.IGNORECASE
            )

            if dates:
                return re.sub(r'\s+', '', dates[0])

        # ---------------------------------------------------------
        # CASO 5:
        # Fecha próxima al número y tipo de operación.
        # ---------------------------------------------------------
        match = re.search(
            r'(' + date_pattern + r')'
            r'.{0,150}?'
            r'[0-9]{6,}'
            r'.{0,100}?'
            r'CO\s*-\s*COMPRA',
            text_norm,
            re.IGNORECASE | re.DOTALL
        )

        if match:
            return re.sub(r'\s+', '', match.group(1))

        # No usamos como respaldo la fecha del encabezado porque
        # puede ser distinta de la fecha de operación.
        return False    
    
    def _extract_pdf_text(self, attachment):
        self.ensure_one()
        if not attachment.datas:
            raise UserError(_('El archivo %s está vacío.') % attachment.name)

        pdf_data = base64.b64decode(attachment.datas)
        errors = []

        # Primer intento: pypdf
        if PdfReader:
            try:
                reader = PdfReader(BytesIO(pdf_data), strict=False)
                text_parts = []
                for page_index, page in enumerate(reader.pages):
                    try:
                        text_parts.append(page.extract_text() or '')
                    except Exception as e:
                        errors.append(
                            'pypdf página %s: %s' % (page_index + 1, e)
                        )

                text = '\n'.join(text_parts).strip()
                if text:
                    return text
            except Exception as e:
                errors.append('pypdf: %s' % e)

        # Segundo intento: PyMuPDF, más tolerante con PDFs raros
        if fitz:
            try:
                doc = fitz.open(stream=pdf_data, filetype='pdf')
                text_parts = []
                for page in doc:
                    text_parts.append(page.get_text('text') or '')

                text = '\n'.join(text_parts).strip()
                if text:
                    return text
            except Exception as e:
                errors.append('PyMuPDF: %s' % e)

        raise UserError(_(
            'No se pudo leer el PDF %s.\n\nDetalle técnico:\n%s'
        ) % (
            attachment.name,
            '\n'.join(errors) or 'Sin detalle'
        ))

    def _parse_amount_ar(self, value):
        if not value:
            return 0.0

        value = str(value).strip()
        value = value.replace('$', '')
        value = value.replace('%', '')
        value = value.replace(' ', '')
        value = value.replace('.', '')
        value = value.replace(',', '.')

        try:
            return float(value)
        except Exception:
            return 0.0
        
    def _parse_date_ar(self, value):
        if not value:
            return False

        value = str(value).strip()
        for date_format in ('%d/%m/%Y', '%d-%m-%Y'):
            try:
                return datetime.strptime(value, date_format).date()
            except ValueError:
                continue
        return False

    def _regex_value(self, text, patterns):
        for pattern in patterns:
            match = re.search(pattern, text, re.IGNORECASE | re.MULTILINE | re.DOTALL)
            if match:
                return match.group(1).strip()
        return False

    def _get_account_by_name(self, account_name):
        account = self.env['account.account'].search([
            ('name', '=ilike', account_name),
            ('company_id', '=', self.company_id.id),
            ('deprecated', '=', False),
        ], limit=1)

        if not account:
            raise UserError(_(
                'No se encontró la cuenta contable "%s" para la compañía "%s".'
            ) % (account_name, self.company_id.display_name))

        return account

    def _find_account(self, code=None, name=None, required=True):
        """
        Busca una cuenta por código y, como respaldo, por nombre.

        El código se usa solamente como atajo: si la cuenta encontrada
        por código no coincide con el nombre esperado se descarta, para
        no imputar en silencio contra una cuenta equivocada cuando el
        plan de cuentas de la compañía usa otra numeración.
        """
        self.ensure_one()

        domain = [
            ('company_id', '=', self.company_id.id),
            ('deprecated', '=', False),
        ]

        if code:
            account = self.env['account.account'].search(
                domain + [('code', '=', code)],
                limit=1,
            )

            if account:
                if not name or normalize_text(name) in normalize_text(account.name):
                    return account

                _logger.warning(
                    'La cuenta %s existe pero se llama "%s" y se esperaba '
                    '"%s". Se busca por nombre.',
                    code,
                    account.name,
                    name,
                )

        if name:
            account = self.env['account.account'].search(
                domain + [('name', '=ilike', name)],
                limit=1,
            )

            if account:
                return account

        if required:
            raise UserError(_(
                'No se encontró la cuenta contable "%s %s" '
                'para la compañía "%s".'
            ) % (
                code or '',
                name or '',
                self.company_id.display_name,
            ))

        return self.env['account.account']

    def _build_settlement_filename(self, provider_code, ref, invoice_date):
        """
        Arma el nombre del PDF que se adjunta a la factura:

            MACRO-1234 16.08.26.pdf

        Banco, últimos 4 dígitos de la referencia y fecha de
        liquidación. Si falta algún dato se omite esa parte en vez de
        dejar un nombre con huecos.
        """
        self.ensure_one()
        company_name = ' '
        if self.company_id.id == 2:
            company_name = 'SBG'
        elif self.company_id.id == 3:
            company_name = 'BCH'
        elif self.company_id.id == 4:
            company_name = 'FT'

        config = LIQUIDATION_PROVIDERS.get(provider_code) or {}
        bank = config.get('short_label') or _('LIQUIDACION')

        parts = [bank]

        digits = re.sub(r'\D', '', ref or '')

        if digits:
            parts[0] = '%s-%s %s' % (bank, digits[-4:], company_name)
        elif ref:
            parts[0] = '%s-%s %s' % (bank, ref, company_name)

        if invoice_date:
            parts.append(invoice_date.strftime('%d.%m.%y'))

        # Caracteres que rompen el nombre de archivo al descargarlo.
        filename = re.sub(r'[\\/:*?"<>|]', '-', ' '.join(parts))

        return '%s.pdf' % filename

    def _attach_settlement_pdf(self, attachment, move, provider_code):
        """
        Copia el PDF importado a la factura, renombrado.

        El original que quedó en el wizard no se toca: se renombra
        solamente la copia que el usuario va a descargar desde la
        factura.
        """
        self.ensure_one()

        filename = self._build_settlement_filename(
            provider_code,
            move.ref,
            move.invoice_date,
        )

        copied = attachment.copy({
            'name': filename,
            'res_model': 'account.move',
            'res_id': move.id,
        })

        # Se registra para ofrecerlo en descarga al terminar. Viaja en
        # el contexto por el mismo motivo que las notificaciones.
        downloads = self.env.context.get('settlement_downloads')

        if downloads is not None:
            downloads.append(copied.id)

        return copied

    def _build_download_action(self, attachment_ids, next_action=False):
        """
        Acción que baja los PDF renombrados y después sigue con
        ``next_action``.

        Con un solo archivo se descarga ese; con varios se arma un ZIP,
        porque Odoo solo puede devolver una acción por llamada.

        Se usa la client action settlement_download_and_open en vez de
        una ir.actions.act_url: la act_url corta la cadena de acciones y
        dejaba de abrirse la factura después de descargar.
        """
        self.ensure_one()

        attachments = self.env['ir.attachment'].browse(
            attachment_ids
        ).exists()

        if not attachments:
            return False

        if len(attachments) == 1:
            return self._download_client_action(
                attachments.id,
                next_action,
            )

        buffer = BytesIO()
        used_names = set()

        with zipfile.ZipFile(
            buffer,
            mode='w',
            compression=zipfile.ZIP_DEFLATED,
        ) as zip_file:
            for attachment in attachments:
                if not attachment.datas:
                    continue

                name = attachment.name or 'liquidacion.pdf'

                # Dos liquidaciones del mismo banco, referencia y fecha
                # darían el mismo nombre y el ZIP las pisaría.
                if name in used_names:
                    base, _sep, extension = name.rpartition('.')
                    index = 2

                    while name in used_names:
                        name = '%s (%s).%s' % (base, index, extension)
                        index += 1

                used_names.add(name)

                zip_file.writestr(
                    name,
                    base64.b64decode(attachment.datas),
                )

        zip_attachment = self.env['ir.attachment'].create({
            'name': 'LIQUIDACIONES %s.zip' % (
                fields.Date.context_today(self).strftime('%d.%m.%y')
            ),
            'datas': base64.b64encode(buffer.getvalue()),
            'type': 'binary',
            'mimetype': 'application/zip',
        })

        return self._download_client_action(
            zip_attachment.id,
            next_action,
        )

    def _download_client_action(self, attachment_id, next_action=False):
        """Descarga el adjunto y encadena la acción siguiente."""
        return {
            'type': 'ir.actions.client',
            'tag': 'settlement_download_and_open',
            'params': {
                'url': '/web/content/%s?download=true' % attachment_id,
                'next': next_action or False,
            },
        }

    def _check_duplicated_move(self, ref, attachment_name=False):
        """Evita reimportar dos veces la misma liquidación."""
        self.ensure_one()

        existing_move = self.env['account.move'].search([
            ('move_type', '=', 'in_invoice'),
            ('partner_id', '=', self.partner_id.id),
            ('company_id', '=', self.company_id.id),
            ('ref', '=', ref),
        ], limit=1)

        if not existing_move:
            return

        message = _(
            'Ya existe una factura de proveedor para la referencia %s: %s'
        ) % (ref, existing_move.display_name)

        if attachment_name:
            message += _('\n\nArchivo: %s') % attachment_name

        raise UserError(message)

    def _get_journal_by_name(self, journal_name):
        journal = self.env['account.journal'].search([
            ('name', '=ilike', journal_name),
            ('company_id', '=', self.company_id.id),
        ], limit=1)

        if not journal:
            raise UserError(_(
                'No se encontró el diario contable "%s" para la compañía "%s".'
            ) % (journal_name, self.company_id.display_name))

        return journal

    def _get_tag_by_name(self, tag_name):
        tag = self.env['account.account.tag'].search([
            ('name', '=ilike', tag_name),
        ], limit=1)

        if not tag:
            raise UserError(_('No se encontró el tag contable "%s".') % tag_name)

        return tag

    def _make_invoice_line(self, name, account, amount, tag=False):
        vals = {
            'name': name,
            'account_id': account.id,
            'quantity': 1,
            'price_unit': amount,
        }

        if tag:
            vals['tax_tag_ids'] = [(6, 0, [tag.id])]

        return (0, 0, vals)

    def _parser_not_implemented(self, label):
        """
        Los parsers pendientes tienen que cortar acá con un mensaje claro.
        Devolver un valor que no sea un account.move rompe después en
        action_import_invoice_settlement al hacer created_moves |= move.
        """
        raise UserError(_(
            'La importación de liquidaciones de "%s" todavía no está '
            'implementada.'
        ) % label)

    def _parse_afip_aduana(self, attachment):
        self.ensure_one()
        return self._parser_not_implemented('AFIP ADUANA')

    def _parse_arca_aduana(self, attachment):
        self.ensure_one()
        return self._parser_not_implemented('ARCA ADUANA')

    def _parse_allaria_descuento(self, attachment):
        self.ensure_one()
        return self._parser_not_implemented('ALLARIA DESCUENTO')

    def _parse_bind_descuento(self, attachment):
        self.ensure_one()

        # El circuito MAV se resuelve entero en
        # action_import_invoice_settlement: procesa los ZIP de una sola
        # vez y devuelve varias facturas más las advertencias. Acá solo
        # llega el circuito estándar, una factura por PDF.
        return self._parse_bind_descuento_standard(attachment)

    def _parse_credicoop_descuento(self, attachment):
        self.ensure_one()
        text = self._extract_pdf_text(attachment)
        invoice_date_raw = self._get_credicoop_operation_date(text)
        operation_number = self._regex_value(text, [
            r'Nro\.?\s*de\s*Operaci[oó]n:\s*([0-9]+)',
            # Caso Credicoop pypdf: fecha invertida y después número
            r'\d{2}/\d{2}/\d{4}\s*Fecha:\s*([0-9]{6,})',
            # Antes de CO - Compra
            r'([0-9]{6,})\s+CO\s*-\s*Compra',
        ])

        tasa_raw = self._regex_value(text, [
            r'Tasa\s*\(TNA\):\s*([\d\.,]+)\s*%',
        ])

        sellos_raw = self._regex_value(text, [
            r'Impuesto de Sellos:\s*Capital\s*\$?\s*([\d\.,]+)',
        ])

        intereses_raw = self._regex_value(text, [
            r'Intereses:\s*\$?\s*([\d\.,]+)',
        ])

        neto_acreditar_raw = self._regex_value(text, [
            r'Neto a Acreditar:\s*\$?\s*([\d\.,]+)',
        ])

        # Base y monto del IVA declarado en el PDF. Solo se usan para
        # controlar la alícuota: el importe lo calcula Odoo con el
        # impuesto IVA 10,5% de la línea de intereses.
        comisiones_raw = self._regex_value(text, [
            r'Total\s+de\s+comisiones:\s*\$?\s*([\d\.,]+)',
            r'([\d\.,]+)\s*\$?\s*Total\s+de\s+comisiones:',
        ])

        iva_intereses_raw = self._regex_value(text, [
            r'IVA\s+Intereses\s+y\s+Comisiones:\s*\$?\s*([\d\.,]+)',
            # pypdf puede invertir etiqueta y valor.
            r'([\d\.,]+)\s*\$?\s*IVA\s+Intereses\s+y\s+Comisiones:',
        ])
        
        iva_percepcion_raw = self._regex_value(text, [
            r'IVA Percepci[oó]n RG 2408:\s*\$?\s*([\d\.,]+)',
        ])
        
        percepcion_agip_raw = self._regex_value(text, [
            r'Perc.Ing.Br.CABA:\s*\$?\s*([\d\.,]+)',
        ])

        invoice_date = self._parse_date_ar(invoice_date_raw)
        # La TNA puede venir como 39,50 o como 39.50; _parse_amount_ar
        # borra los puntos y devolvería 3950.
        tasa = self._parse_amount_mixed(tasa_raw)
        sellos = self._parse_amount_ar(sellos_raw)
        intereses = self._parse_amount_ar(intereses_raw)
        neto_acreditar = self._parse_amount_ar(neto_acreditar_raw)
        iva_percepcion = self._parse_amount_ar(iva_percepcion_raw)
        percepcion_agip = self._parse_amount_ar(percepcion_agip_raw)
        comisiones = self._parse_amount_ar(comisiones_raw)
        iva_intereses = self._parse_amount_ar(iva_intereses_raw)

        if not invoice_date:
            raise UserError(_(
                'No se pudo detectar la fecha de operación en %s.\n\n'
                'Valor encontrado: %r\n\n'
                'Texto extraído:\n%s'
            ) % (
                attachment.name,
                invoice_date_raw,
                text[:2500],
            ))

        if not operation_number:
            raise UserError(_('No se pudo detectar el número de operación en %s.') % attachment.name)

        ref = 'DTO-%s' % operation_number
        self._check_duplicated_move(ref, attachment.name)

        journal_id = self._get_journal_by_name('LIQ DESCUENTO CH')
        account_intereses = self._get_account_by_name('Intereses por descuento de CHPD')
        account_banco = self._get_account_by_name('Banco Credicoop CC $')
        account_impuestos = self._get_account_by_name('Impuestos Varios')
        # El IVA sale de la alícuota que declara el PDF: si vino al
        # 21 %, la factura se crea al 21 % y se avisa.
        tax_iva = self._get_vat_tax_for_amount(
            attachment,
            iva_amount=iva_intereses,
            base_amount=intereses + comisiones,
            label=_('IVA sobre intereses y comisiones'),
        )
        tax_perc_iibb_caba = self._get_tax_by_name('Percepción IIBB CABA Sufrida')
        tax_perc_iva = self._get_tax_by_name('Percepción IVA Sufrida')
        tax_iva_no_corresponde = self._get_tax_by_name('IVA No Corresponde')
        invoice_lines = []
        # 1) INTERESES CON IMPUESTOS
        if intereses:
            invoice_lines.append((0, 0, {
                'name': '',
                'account_id': account_intereses.id,
                'quantity': 1,
                'price_unit': intereses,
                'tax_ids': [(6, 0, [
                    tax_iva.id,
                    tax_perc_iibb_caba.id,
                    tax_perc_iva.id,
                ])],
            }))

        # 2) NETO ACREDITADO
        if neto_acreditar:
            invoice_lines.append((0, 0, {
                'name': '',
                'account_id': account_banco.id,
                'quantity': 1,
                'price_unit': neto_acreditar,
                'tax_ids': [(6, 0, [tax_iva_no_corresponde.id])],
            }))

        # 3) IMPUESTO DE SELLOS
        if sellos:
            invoice_lines.append((0, 0, {
                'name': '',
                'account_id': account_impuestos.id,
                'quantity': 1,
                'price_unit': sellos,
                'tax_ids': [(6, 0, [tax_iva_no_corresponde.id])],
            }))

        move_vals = {
            'move_type': 'in_invoice',
            'partner_id': self.partner_id.id,
            'company_id': self.company_id.id,
            'invoice_date': invoice_date,
            'date': invoice_date,
            'invoice_date_due': invoice_date,
            'ref': ref,
            'tna_porcent': tasa,
            'invoice_line_ids': invoice_lines,
            'journal_id': journal_id.id,
        }

        move = self.env['account.move'].with_company(self.company_id).with_context(
            check_move_validity=False
        ).create(move_vals)

        move = move.with_context(check_move_validity=False)
        move._recompute_dynamic_lines(recompute_all_taxes=True)
        # No tocar IVA 10.5%, ese lo calcula Odoo.
        self._force_tax_amount(move, tax_perc_iva, iva_percepcion)
        self._force_tax_amount(move, tax_perc_iibb_caba, percepcion_agip)
        # Recalcula la línea de proveedor / cuenta a pagar.
        move._recompute_payment_terms_lines()
        # Último control.
        move._check_balanced()
        self._attach_settlement_pdf(attachment, move, 'credicoop_descuento')
        self.validation_payment_settlement(move)
        return move
    
    def _parse_macro_descuento(self, attachment):
        self.ensure_one()
        text = self._extract_pdf_text(attachment)
        # Acepta los dos formatos: 20,641,319.23 y 20.641.319,23.
        # El lookahead final evita partir un importe sin decimales
        # (20.641.319 se leería como 20.641.31).
        amount_pattern = r'(?:\d{1,3}(?:[.,]\d{3})+|\d+)[.,]\d{2}(?!\d)'

        # ==========================================================
        # CABECERA
        # ==========================================================

        invoice_date_raw = self._regex_value(text, [
            r'Fecha\s+Valor\s*:\s*(\d{2}/\d{2}/\d{4})',
        ])

        operation_number = self._regex_value(text, [
            r'Nro\.?\s*Operaci[oó]n\s*:\s*([0-9\-]+)',
        ])

        tasa_raw = self._regex_value(text, [
            r'T\.?\s*N\.?\s*A\.?\s*:\s*([\d\.,]+)\s*%',
        ])

        # ==========================================================
        # IMPUESTOS IDENTIFICADOS POR ETIQUETA
        # ==========================================================

        # El PDF puede traer varias bases imponibles, una por alícuota,
        # y las que no aplican vienen en cero:
        #
        #   Base Imponible 10.500%   157,090.18
        #   Base Imponible 21.000%   0.00
        #
        # Nos quedamos con la primera que tenga importe, que es la que
        # define el IVA de la operación.
        base_matches = re.findall(
            rf'Base\s+Imponible\s+([\d.,]+)\s*%\s*({amount_pattern})',
            text,
            re.IGNORECASE,
        )

        iva_rate_raw = False
        iva_105_raw = False

        for rate_candidate, amount_candidate in base_matches:
            if self._parse_amount_mixed(amount_candidate) > 0:
                iva_rate_raw = rate_candidate
                iva_105_raw = amount_candidate
                break

        # Respaldo para los formatos que solo traen la etiqueta.
        if not iva_105_raw:
            iva_105_raw = self._regex_value(text, [
                rf'IVA\s+Base\s*:\s*({amount_pattern})',
            ])

        percepcion_iibb_raw = self._regex_value(text, [
            rf'Percepci[oó]n\s+de\s+IIBB\s+de\s+la\s+Ciudad\s+'
            rf'A\.?\s+de\s+Bs\.?\s*As\.?\s*({amount_pattern})',

            # Acotado: con re.DOTALL un .*? puede saltar de página y
            # capturar un importe que no tiene nada que ver.
            rf'Percepci[oó]n\s+de\s+IIBB.{{0,120}}?({amount_pattern})',
        ])

        sellos_raw = self._regex_value(text, [
            rf'Sellos\s+de\s+Ciudad\s+Autonoma\s+de\s+Buenos\s+Aires'
            rf'\s*({amount_pattern})',

            rf'Sellos\s+de\s+Ciudad\s+Aut[oó]noma\s+de\s+Buenos\s+Aires'
            rf'\s*({amount_pattern})',

            rf'Sellos.{{0,120}}?Buenos\s+Aires\s*({amount_pattern})',
        ])

        # ==========================================================
        # FILA DE TOTALES
        #
        # Ejemplo:
        # 108,870,149.77
        # 0.00
        # 108,870,149.77
        # 1,673,276.00
        # 0.00
        # 0.00
        # 107,196,873.77 Totales:
        # ==========================================================

        totals_match = re.search(
            rf'({amount_pattern})\s+'
            rf'({amount_pattern})\s+'
            rf'({amount_pattern})\s+'
            rf'({amount_pattern})\s+'
            rf'({amount_pattern})\s+'
            rf'({amount_pattern})\s+'
            rf'({amount_pattern})\s+Totales\s*:',
            text,
            re.IGNORECASE | re.MULTILINE
        )

        total_factura_raw = False
        intereses_raw = False
        liquidado_antes_impuestos_raw = False

        if totals_match:
            total_factura_raw = totals_match.group(1)
            intereses_raw = totals_match.group(4)
            liquidado_antes_impuestos_raw = totals_match.group(7)

        # ==========================================================
        # CONVERSIÓN DE VALORES INICIALES
        # ==========================================================

        invoice_date = self._parse_date_ar(invoice_date_raw)
        tna_porcent = self._parse_amount_mixed(tasa_raw)

        iva_105_pdf = self._parse_amount_mixed(iva_105_raw)
        iva_rate_pdf = self._parse_amount_mixed(iva_rate_raw)
        percepcion_iibb_pdf = self._parse_amount_mixed(
            percepcion_iibb_raw
        )
        sellos = self._parse_amount_mixed(sellos_raw)

        intereses = self._parse_amount_mixed(intereses_raw)

        total_factura_pdf = self._parse_amount_mixed(
            total_factura_raw
        )

        liquidado_antes_impuestos = self._parse_amount_mixed(
            liquidado_antes_impuestos_raw
        )

        # ==========================================================
        # RESUMEN DINÁMICO DE MACRO
        #
        # Puede venir como:
        #
        # IVA Percepción:
        # Otros Impuestos:
        # Neto Liquidado:
        # 25,099.14
        # 133,601.36
        # 106,862,479.29
        #
        # O puede traer solamente:
        #
        # Otros Impuestos:
        # Neto Liquidado:
        # 122,667.48
        # 28,111,554.61
        #
        # O puede incluir también IVA Base:
        #
        # IVA Base: 60,146.34
        # 8,592.33
        # 48,651.52
        # 29,309,787.51
        # ==========================================================

        summary_starts = list(re.finditer(
            r'IVA\s+Percepci[oó]n\s*:|Otros\s+Impuestos\s*:',
            text,
            re.IGNORECASE
        ))

        summary_values_raw = []

        if summary_starts:
            # Tomamos la última aparición porque suele corresponder
            # al resumen final del PDF.
            summary_start = summary_starts[-1].start()

            # Longitud suficiente para cubrir el bloque, pero evitando
            # procesar todo el PDF.
            summary_text = text[summary_start:summary_start + 1800]

            stop_positions = []

            stop_patterns = [
                r'Recibimos\s+del\s+BANCO\s+MACRO',
                r'Gastos\s+Globales\s*:',
                r'Liquidaci[oó]n\s+de\s+Operaciones\s+de\s+Descuento',
                r'P[aá]gina\s+\d+\s*/\s*\d+',
            ]

            for stop_pattern in stop_patterns:
                stop_match = re.search(
                    stop_pattern,
                    summary_text,
                    re.IGNORECASE
                )

                if stop_match and stop_match.start() > 0:
                    stop_positions.append(stop_match.start())

            if stop_positions:
                summary_text = summary_text[:min(stop_positions)]

            summary_values_raw = re.findall(
                amount_pattern,
                summary_text
            )

        summary_values = [
            self._parse_amount_mixed(value)
            for value in summary_values_raw
            if self._parse_amount_mixed(value) > 0
        ]

        # Si IVA Base está dentro del bloque, se elimina porque ya
        # está identificado por separado.
        if iva_105_pdf and summary_values:
            iva_base_index = False

            for index, value in enumerate(summary_values):
                if abs(value - iva_105_pdf) <= 0.05:
                    iva_base_index = index
                    break

            if iva_base_index is not False:
                summary_values.pop(iva_base_index)

        # Valores que buscamos dentro del resumen.
        iva_percepcion_pdf = 0.0
        otros_impuestos_pdf = 0.0
        neto_liquidado = 0.0

        # Otros impuestos normalmente es:
        # percepción IIBB + sellos.
        expected_otros_impuestos = round(
            percepcion_iibb_pdf + sellos,
            2
        )

        # Buscamos dentro del resumen el importe que coincida con
        # IIBB + Sellos.
        if summary_values and expected_otros_impuestos:
            closest_index = min(
                range(len(summary_values)),
                key=lambda index: abs(
                    summary_values[index] - expected_otros_impuestos
                )
            )

            closest_value = summary_values[closest_index]

            tolerance = max(
                0.05,
                abs(expected_otros_impuestos) * 0.0001
            )

            if abs(closest_value - expected_otros_impuestos) <= tolerance:
                otros_impuestos_pdf = closest_value
                summary_values.pop(closest_index)

        # Si no estaba discriminado, usamos IIBB + Sellos.
        if not otros_impuestos_pdf:
            otros_impuestos_pdf = expected_otros_impuestos

        # De lo que queda en el resumen, la percepción de IVA es un
        # importe chico. Los importes grandes son el neto liquidado o
        # el neto sin impuestos: tomar el mayor como neto rompía el
        # cálculo cuando el resumen no lo incluía, así que se separan
        # por tamaño contra el liquidado antes de impuestos.
        neto_candidates = []
        percepcion_candidates = []

        if summary_values:
            big_value_limit = (liquidado_antes_impuestos or 0.0) * 0.5

            for value in summary_values:
                if value <= 0:
                    continue

                if big_value_limit and value >= big_value_limit:
                    neto_candidates.append(value)
                else:
                    percepcion_candidates.append(value)

        if percepcion_candidates:
            iva_percepcion_pdf = min(percepcion_candidates)

        # ==========================================================
        # RESPALDO MATEMÁTICO PARA PERCEPCIÓN IVA
        #
        # Si el resumen trae el neto pero no la percepción, se despeja:
        #
        # Liquidado antes de impuestos
        # - Neto liquidado
        # - IVA
        # - Otros impuestos
        # = Percepción IVA
        # ==========================================================

        if (
            not iva_percepcion_pdf
            and neto_candidates
            and liquidado_antes_impuestos
        ):
            residual_iva_percepcion = round(
                liquidado_antes_impuestos
                - max(neto_candidates)
                - iva_105_pdf
                - otros_impuestos_pdf,
                2
            )

            if residual_iva_percepcion > 0.01:
                iva_percepcion_pdf = residual_iva_percepcion

        # ==========================================================
        # NETO LIQUIDADO
        #
        # Se calcula en lugar de leerlo del resumen: el orden de los
        # importes cambia según el formato de Macro y hay PDF que ni
        # siquiera lo incluyen en ese bloque (lo imprimen al final,
        # como "Neto Liquidado:").
        #
        # Liquidado antes de impuestos
        # - IVA
        # - Percepción IVA
        # - Otros impuestos
        # = Neto liquidado
        # ==========================================================

        if liquidado_antes_impuestos:
            neto_liquidado = round(
                liquidado_antes_impuestos
                - iva_105_pdf
                - iva_percepcion_pdf
                - otros_impuestos_pdf,
                2
            )

        # Respaldo usando el total de la operación.
        if not neto_liquidado and total_factura_pdf:
            neto_liquidado = round(
                total_factura_pdf
                - intereses
                - sellos
                - iva_105_pdf
                - iva_percepcion_pdf
                - percepcion_iibb_pdf,
                2
            )

        # ==========================================================
        # VALIDACIONES
        # ==========================================================

        if not invoice_date:
            raise UserError(_(
                'No se pudo detectar la fecha en %s.'
            ) % attachment.name)

        if not operation_number:
            raise UserError(_(
                'No se pudo detectar el número de operación en %s.'
            ) % attachment.name)

        if not intereses:
            raise UserError(_(
                'No se pudo detectar el interés en %s.'
            ) % attachment.name)

        if not neto_liquidado:
            raise UserError(_(
                'No se pudo detectar ni calcular el neto liquidado '
                'en %s.\n\n'
                'Total operación: %s\n'
                'Liquidado antes de impuestos: %s\n'
                'Intereses: %s\n'
                'IVA 10,5%%: %s\n'
                'Percepción IVA: %s\n'
                'Percepción IIBB: %s\n'
                'Sellos: %s\n'
                'Otros impuestos: %s'
            ) % (
                attachment.name,
                total_factura_pdf,
                liquidado_antes_impuestos,
                intereses,
                iva_105_pdf,
                iva_percepcion_pdf,
                percepcion_iibb_pdf,
                sellos,
                otros_impuestos_pdf,
            ))

        # ==========================================================
        # REFERENCIA
        # ==========================================================

        operation_digits = re.sub(
            r'\D',
            '',
            operation_number
        )

        ref_number = (
            operation_digits[-5:]
            if operation_digits
            else operation_number
        )

        ref = 'DTO-%s' % ref_number

        self._check_duplicated_move(ref, attachment.name)

        # ==========================================================
        # CUENTAS, DIARIO E IMPUESTOS
        # ==========================================================

        journal_id = self._get_journal_by_name('LIQ DESCUENTO CH')
        account_intereses = self._get_account_by_name('Intereses por descuento de CHPD')
        account_banco = self._get_account_by_name('Banco Macro CC $')
        account_impuestos = False
        if sellos > 0:
            account_impuestos = self._get_account_by_name('Impuestos Varios')

        # El IVA sale de la alícuota del PDF: si vino al 21 %, la
        # factura se crea al 21 % y se avisa.
        tax_iva = self._get_vat_tax_for_amount(
            attachment,
            iva_amount=iva_105_pdf,
            base_amount=intereses,
            declared_rate=iva_rate_pdf,
            label=_('IVA sobre intereses'),
        )
        tax_perc_iibb_caba = False
        tax_perc_iva = False
        if percepcion_iibb_pdf > 0:
            tax_perc_iibb_caba = self._get_tax_by_name('Percepción IIBB CABA Sufrida')

        if iva_percepcion_pdf > 0:
            tax_perc_iva = self._get_tax_by_name('Percepción IVA Sufrida')

        # Solo se agregan los impuestos realmente presentes.
        interest_tax_ids = [tax_iva.id]
        if tax_perc_iibb_caba:
            interest_tax_ids.append(tax_perc_iibb_caba.id)

        if tax_perc_iva:
            interest_tax_ids.append(tax_perc_iva.id)

        # ==========================================================
        # LÍNEAS DE FACTURA
        # ==========================================================
        invoice_lines = [
            # Intereses
            (0, 0, {
                'name': '',
                'account_id': account_intereses.id,
                'quantity': 1,
                'price_unit': intereses,
                'tax_ids': [(6, 0, interest_tax_ids)],
            }),

            # Neto liquidado
            (0, 0, {
                'name': '',
                'account_id': account_banco.id,
                'quantity': 1,
                'price_unit': neto_liquidado,
                'tax_ids': [(6, 0, [])],
            }),
        ]

        # Sellos solo cuando existe.
        if sellos > 0:
            invoice_lines.append((0, 0, {
                'name': 'Impuesto de Sellos: Capital',
                'account_id': account_impuestos.id,
                'quantity': 1,
                'price_unit': sellos,
                'tax_ids': [(6, 0, [])],
            }))

        # ==========================================================
        # CREACIÓN DE FACTURA
        # ==========================================================
        move_vals = {
            'move_type': 'in_invoice',
            'partner_id': self.partner_id.id,
            'company_id': self.company_id.id,
            'invoice_date': invoice_date,
            'date': invoice_date,
            'invoice_date_due': invoice_date,
            'ref': ref,
            'tna_porcent': tna_porcent,
            'invoice_line_ids': invoice_lines,
            'journal_id': journal_id.id,
        }

        move = (self.env['account.move'].with_company(self.company_id).with_context(check_move_validity=False).create(move_vals))
        move = move.with_context(check_move_validity=False)
        move._recompute_dynamic_lines(recompute_all_taxes=True)
        # El IVA 10,5% se calcula automáticamente.
        # Las percepciones se reemplazan por los importes exactos del PDF.
        if tax_perc_iva and iva_percepcion_pdf > 0:
            self._force_tax_amount(
                move,
                tax_perc_iva,
                iva_percepcion_pdf
            )
            
        if tax_perc_iibb_caba and percepcion_iibb_pdf > 0:
            self._force_tax_amount(
                move,
                tax_perc_iibb_caba,
                percepcion_iibb_pdf
            )

        # Actualiza la cuenta a pagar luego de modificar impuestos.
        move._recompute_payment_terms_lines()
        move._check_balanced()

        # ==========================================================
        # CONTROL DE CIERRE
        #
        # El resumen de Macro se deduce con heurísticas (el mayor
        # importe es el neto, el menor la percepción de IVA, etc.).
        # Si alguna sale mal la factura igual queda cuadrada, porque
        # _recompute_payment_terms_lines ajusta la línea a pagar, y el
        # error pasa desapercibido.
        #
        # Intereses + Neto + Sellos + IVA 10,5% + Percepciones tiene
        # que dar el total de la operación informado en el PDF.
        # ==========================================================
        currency = move.currency_id or self.company_id.currency_id

        if total_factura_pdf and currency.compare_amounts(
            move.amount_total,
            total_factura_pdf,
        ) != 0:
            raise UserError(_(
                'Los importes leídos de %s no cierran contra el total '
                'de la operación.\n\n'
                'Total operación (PDF): %.2f\n'
                'Total factura calculado: %.2f\n'
                'Diferencia: %.2f\n\n'
                'Detalle de lo detectado:\n'
                'Liquidado antes de impuestos: %.2f\n'
                'Intereses: %.2f\n'
                'Neto liquidado: %.2f\n'
                'IVA 10,5%%: %.2f\n'
                'Percepción IVA: %.2f\n'
                'Percepción IIBB: %.2f\n'
                'Sellos: %.2f'
            ) % (
                attachment.name,
                total_factura_pdf,
                move.amount_total,
                move.amount_total - total_factura_pdf,
                liquidado_antes_impuestos,
                intereses,
                neto_liquidado,
                iva_105_pdf,
                iva_percepcion_pdf,
                percepcion_iibb_pdf,
                sellos,
            ))

        self._attach_settlement_pdf(attachment, move, 'macro_descuento')
        self.validation_payment_settlement(move)

        return move

    def _parse_nacion_descuento(self, attachment):
        self.ensure_one()
        text = self._extract_pdf_text(attachment)
        invoice_date_raw = self._regex_value(text, [
            r'Fecha\s+de\s+Emisi[oó]n\s+(\d{2}[-/]\d{2}[-/]\d{4})',
        ])

        operation_number = self._regex_value(text, [
            r'Detalles:\s*Pr[eé]stamo\s*N[°º]?\s*([0-9]+)',
            r'Pr[eé]stamo\s*N[°º]?\s*([0-9]+)',
        ])

        # Nación tiene varias TNA por rango. Uso la mayor para guardar en liquidation_tna.
        tna_values = re.findall(
            r'TNA\s+([\d\.,]+)\s*%',
            text,
            re.IGNORECASE
        )

        tasa = 0.0
        if tna_values:
            # _parse_amount_mixed y no _parse_amount_ar: este último
            # borra los puntos y convertiría 45.50 en 4550.
            tasa = max([self._parse_amount_mixed(v) for v in tna_values])

        intereses_raw = self._regex_value(text, [
            r'Inter[eé]s:\s*\$\s*([\d\.\,]+)',
        ])

        sellos_raw = self._regex_value(text, [
            r'SELLOS\s+CABA\s+PESOS\s+[\d\.,]+%\s*\$\s*([\d\.\,]+)',
            r'SELLOS\s+CABA.*?\$\s*([\d\.\,]+)',
        ])

        neto_raw = self._regex_value(text, [
            r'IMPORTE\s+NETO\s+PESOS\s*\$\s*([\d\.\,]+)',
        ])

        # Antes el patrón exigía 10,50%: ahora se captura la alícuota
        # para poder aplicar la que realmente trae la liquidación.
        iva_match = re.search(
            r'IVA\s+PESOS\s+([\d\.,]+)\s*%\s*\$?\s*([\d\.,]+)',
            text,
            re.IGNORECASE,
        )

        iva_rate_raw = iva_match.group(1) if iva_match else False
        iva_raw = iva_match.group(2) if iva_match else False

        # El porcentaje puede ser 1,50%, 3,00%, 3,50% o incluso estar vacío.
        percepcion_iva_match = re.search(
            r'PERCEP\.?\s*IVA\s*RIN\s*PESOS'
            r'(?:\s+([\d\.,]+)\s*%)?'
            r'\s*\$?\s*([\d\.,]+)',
            text,
            re.IGNORECASE
        )

        percepcion_iva_rate_raw = False
        percepcion_iva_raw = False

        if percepcion_iva_match:
            percepcion_iva_rate_raw = percepcion_iva_match.group(1)
            percepcion_iva_raw = percepcion_iva_match.group(2)


        percepcion_iibb_match = re.search(
            r'PERC\s*I\.?\s*B\.?\s*CABA\s*PESOS'
            r'(?:\s+([\d\.,]+)\s*%)?'
            r'\s*\$?\s*([\d\.,]+)',
            text,
            re.IGNORECASE
        )

        percepcion_iibb_rate_raw = False
        percepcion_iibb_raw = False

        if percepcion_iibb_match:
            percepcion_iibb_rate_raw = percepcion_iibb_match.group(1)
            percepcion_iibb_raw = percepcion_iibb_match.group(2)


        
        journal_id = self._get_journal_by_name('LIQ DESCUENTO CH')
        invoice_date = self._parse_date_ar(invoice_date_raw)
        intereses = self._parse_amount_ar(intereses_raw)
        sellos = self._parse_amount_ar(sellos_raw)
        neto = self._parse_amount_ar(neto_raw)
        # El importe del IVA lo calcula Odoo; el del PDF y su alícuota
        # se usan para elegir el impuesto correcto y para control/log.
        iva_pdf = self._parse_amount_ar(iva_raw)
        iva_rate_pdf = self._parse_amount_mixed(iva_rate_raw)
        percepcion_iva_pdf = self._parse_amount_ar(percepcion_iva_raw)
        percepcion_iibb_pdf = self._parse_amount_ar(percepcion_iibb_raw)

        percepcion_iva_rate = self._parse_amount_ar(percepcion_iva_rate_raw)
        percepcion_iibb_rate = self._parse_amount_ar(percepcion_iibb_rate_raw)

        if not invoice_date:
            raise UserError(_('No se pudo detectar la fecha en %s.') % attachment.name)

        if not operation_number:
            raise UserError(_('No se pudo detectar el número de préstamo/operación en %s.') % attachment.name)

        if not intereses:
            raise UserError(_('No se pudo detectar el interés en %s.') % attachment.name)

        if not neto:
            raise UserError(_('No se pudo detectar el importe neto en %s.') % attachment.name)

        if not sellos:
            raise UserError(_('No se pudo detectar Sellos CABA en %s.') % attachment.name)

        ref = 'DTO-%s' % operation_number
        self._check_duplicated_move(ref, attachment.name)

        account_intereses = self._get_account_by_name('Intereses por descuento de CHPD')
        account_impuestos = self._get_account_by_name('Impuestos Varios')
        account_banco = self._get_account_by_name('Banco Nacion Argentina CC $')
        # El IVA sale de la alícuota del PDF: si vino al 21 %, la
        # factura se crea al 21 % y se avisa.
        tax_iva = self._get_vat_tax_for_amount(
            attachment,
            iva_amount=iva_pdf,
            base_amount=intereses,
            declared_rate=iva_rate_pdf,
            label=_('IVA sobre intereses'),
        )
        tax_perc_iibb_caba = self._get_tax_by_name('Percepción IIBB CABA Sufrida')
        tax_perc_iva = self._get_tax_by_name('Percepción IVA Sufrida')

        invoice_lines = [
            # 1) Intereses con impuestos automáticos
            (0, 0, {
                'name': '',
                'account_id': account_intereses.id,
                'quantity': 1,
                'price_unit': intereses,
                'tax_ids': [(6, 0, [
                    tax_iva.id,
                    tax_perc_iibb_caba.id,
                    tax_perc_iva.id,
                ])],
            }),

            # 2) Sellos CABA
            (0, 0, {
                'name': '',
                'account_id': account_impuestos.id,
                'quantity': 1,
                'price_unit': sellos,
                'tax_ids': [(6, 0, [])],
            }),

            # 3) Neto acreditado banco
            (0, 0, {
                'name': '',
                'account_id': account_banco.id,
                'quantity': 1,
                'price_unit': neto,
                'tax_ids': [(6, 0, [])],
            }),
        ]

        move_vals = {
            'move_type': 'in_invoice',
            'partner_id': self.partner_id.id,
            'company_id': self.company_id.id,
            'invoice_date': invoice_date,
            'date': invoice_date,
            'invoice_date_due': invoice_date,
            'ref': ref,
            'tna_porcent': tasa,
            'invoice_line_ids': invoice_lines,
            'journal_id': journal_id.id,
        }

        move = self.env['account.move'].with_company(self.company_id).with_context(
            check_move_validity=False
        ).create(move_vals)

        move = move.with_context(check_move_validity=False)
        move._recompute_dynamic_lines(recompute_all_taxes=True)
        # No tocar IVA 10.5%, ese lo calcula Odoo.
        self._force_tax_amount(move, tax_perc_iva, percepcion_iva_pdf)
        self._force_tax_amount(move, tax_perc_iibb_caba, percepcion_iibb_pdf)
        # Recalcula la línea de proveedor / cuenta a pagar.
        move._recompute_payment_terms_lines()
        # Último control.
        move._check_balanced()
        self._attach_settlement_pdf(attachment, move, 'nacion_descuento')
        self.validation_payment_settlement(move)
        return move

    def _parse_provincia_descuento(self, attachment):
        self.ensure_one()
        return self._parser_not_implemented('PROVINCIA DESCUENTO')

    def _parse_itau_descuento(self, attachment):
        self.ensure_one()
        return self._parser_not_implemented('ITAU DESCUENTO')

    def _parse_santander_descuento(self, attachment):
        self.ensure_one()
        return self._parser_not_implemented('SANTANDER DESCUENTO')

    def _parse_supervielle_descuento(self, attachment):
        self.ensure_one()
        return self._parser_not_implemented('SUPERVIELLE DESCUENTO')


    def _register_payment_group_match(self, entries, payment_groups):
        """
        Deja constancia del cruce en el chatter de cada factura y
        devuelve la advertencia si hubo diferencia de centavos.
        """
        self.ensure_one()

        invoiced_total = round(
            sum(entry['move'].amount_total for entry in entries), 2
        )

        payment_total = round(
            sum(
                payment_group.x_payments_amount or 0.0
                for payment_group in payment_groups
            ), 2
        )

        difference = round(invoiced_total - payment_total, 2)

        body = _(
            'Liquidación validada por %.2f contra %s Orden(es) de Pago: '
            '%s (%.2f).'
        ) % (
            invoiced_total,
            len(payment_groups),
            ', '.join(payment_groups.mapped('display_name')),
            payment_total,
        )

        if difference:
            body += _(
                ' Quedó una diferencia de %.2f, dentro de la tolerancia '
                'de centavos.'
            ) % difference

        for entry in entries:
            entry['move'].message_post(body=body)

        if not difference:
            return False

        return _(
            'Diferencia de %.2f entre %s factura(s) por %.2f y la(s) '
            'Orden(es) de Pago %s por %.2f. Se importó igual por ser una '
            'diferencia de centavos.'
        ) % (
            difference,
            len(entries),
            invoiced_total,
            ', '.join(payment_groups.mapped('display_name')),
            payment_total,
        )

    def _describe_unmatched_entry(self, entry, unmatched):
        """Motivo por el que una factura no se importó."""
        self.ensure_one()

        available = ', '.join(
            '%s: %.2f' % (
                payment_group.display_name,
                payment_group.x_payments_amount or 0.0,
            )
            for payment_group in self.account_payment_group_ids
        ) or _('ninguna')

        message = _(
            'No se importó "%s": la liquidación es de %.2f y no coincide '
            'con ninguna Orden de Pago ni con la suma de varias. Órdenes '
            'seleccionadas: %s.'
        ) % (
            entry['attachment'].name,
            entry['move'].amount_total,
            available,
        )

        # Cuando quedaron varias afuera, el dato útil es cuánto suman
        # entre todas: suele ser el número que el usuario esperaba ver.
        if len(unmatched) > 1:
            message += _(' Las %s liquidaciones no importadas suman %.2f.') % (
                len(unmatched),
                round(
                    sum(item['move'].amount_total for item in unmatched), 2
                ),
            )

        return message

    def _match_entries_with_payment_groups(self, entries):
        """
        Cruza las facturas creadas con las O.P. seleccionadas.

        Funciona en los dos sentidos:

        - varias O.P. que sumadas cubren una factura;
        - varias facturas que sumadas cubren una O.P.

        Se busca primero la coincidencia exacta de todo el lote y recién
        después se admite la diferencia de centavos, para no gastar la
        tolerancia en un cruce que podía cerrar exacto.

        Devuelve (matched, unmatched, notifications).
        """
        self.ensure_one()

        if not self.account_payment_group_ids:
            # Sin O.P. seleccionadas no se valida nada.
            return list(entries), [], []

        if 'x_payments_amount' not in self.env['account.payment.group']._fields:
            _logger.warning(
                'account.payment.group no tiene el campo '
                'x_payments_amount. No se valida el total de las '
                'liquidaciones importadas.'
            )
            return list(entries), [], []

        used_ids = set()
        matched = []
        pending = list(entries)
        notifications = []

        for tolerance in (0.0, PAYMENT_MATCH_CENTS_TOLERANCE):
            # 1) Una factura contra una o varias O.P.
            still_pending = []

            for entry in pending:
                payment_groups = self._find_matching_payment_groups(
                    entry['move'].amount_total,
                    used_ids,
                    tolerance=tolerance,
                )

                if not payment_groups:
                    still_pending.append(entry)
                    continue

                used_ids.update(payment_groups.ids)
                matched.append(entry)

                warning = self._register_payment_group_match(
                    [entry], payment_groups
                )

                if warning:
                    notifications.append(warning)

            pending = still_pending

            # 2) Varias facturas contra una o varias O.P.
            grouped, pending, grouped_notifications = (
                self._match_grouped_entries(pending, used_ids, tolerance)
            )

            matched.extend(grouped)
            notifications.extend(grouped_notifications)

            if not pending:
                break

        return matched, pending, notifications

    def _match_grouped_entries(self, pending, used_ids, tolerance=0.0):
        """
        Busca conjuntos de facturas cuya suma coincida con una o varias
        O.P. libres.

        Empieza por el conjunto más grande, que es el caso habitual:
        todas las liquidaciones del lote pagadas con una sola orden.
        """
        self.ensure_one()

        matched = []
        notifications = []
        remaining = list(pending)

        while len(remaining) >= 2:
            found = False

            max_size = min(len(remaining), MAX_MOVES_FOR_GROUPED_MATCH)

            for size in range(max_size, 1, -1):
                for combination in itertools.combinations(remaining, size):
                    total = round(
                        sum(
                            entry['move'].amount_total
                            for entry in combination
                        ), 2
                    )

                    payment_groups = self._find_matching_payment_groups(
                        total,
                        used_ids,
                        tolerance=tolerance,
                    )

                    if not payment_groups:
                        continue

                    used_ids.update(payment_groups.ids)

                    warning = self._register_payment_group_match(
                        list(combination), payment_groups
                    )

                    if warning:
                        notifications.append(warning)

                    for entry in combination:
                        matched.append(entry)
                        remaining.remove(entry)

                    found = True
                    break

                if found:
                    break

            # Cada vuelta saca al menos dos facturas, así que el bucle
            # termina siempre.
            if not found:
                break

        return matched, remaining, notifications

    def validation_payment_settlement(self, move):
        """
        Marca is_payment_settlement según el total de la factura coincida
        con el importe de la Orden de Pago.

        Se valida contra la O.P. que eligió el usuario en el wizard. Si no
        seleccionó ninguna se busca entre todas las del proveedor, que era
        el comportamiento anterior.
        """
        self.ensure_one()

        payment_group_model = self.env['account.payment.group']

        if 'x_payments_amount' not in payment_group_model._fields:
            _logger.warning(
                'account.payment.group no tiene el campo x_payments_amount. '
                'No se puede validar la liquidación de la factura %s.',
                move.display_name,
            )
            return

        candidates = self.account_payment_group_ids

        if not candidates:
            candidates = payment_group_model.search([
                ('partner_id', '=', self.partner_id.id),
                ('company_id', '=', self.company_id.id),
            ])

        # Acepta que el total lo cubra la suma de varias O.P., y compara
        # con compare_amounts en vez de un '=' contra un float: un
        # centavo de redondeo dejaba la factura sin marcar.
        matched = self._find_matching_payment_groups(
            move.amount_total,
            payment_groups=candidates,
        )

        move.write({'is_payment_settlement': bool(matched)})

        if not matched:
            _logger.warning(
                'La factura %s por %.2f no coincide con el importe de '
                'ninguna Orden de Pago de %s.',
                move.display_name,
                move.amount_total,
                self.partner_id.display_name,
            )

    #---------------------------------------------------------
    # BIND DESCUENTO
    #---------------------------------------------------------
    def _parse_bind_descuento_standard(self, attachment):
        self.ensure_one()

        def _amount_required(text, pattern, label):
            m = re.search(pattern, text, re.I)
            if not m:
                raise UserError(_(
                    'No se pudo leer el importe de "%s" en %s.'
                ) % (label, attachment.name))
            return self._parse_amount_mixed(m.group(1))

        def _rate_and_amount_required(text, pattern, label):
            """Igual que _amount_required, pero devuelve (alícuota, importe)."""
            m = re.search(pattern, text, re.I)
            if not m:
                raise UserError(_(
                    'No se pudo leer el importe de "%s" en %s.'
                ) % (label, attachment.name))
            return (
                self._parse_amount_mixed(m.group(1)),
                self._parse_amount_mixed(m.group(2)),
            )

        # _extract_pdf_text hace el fallback a PyMuPDF y da un error
        # legible si falta la librería. Llamar a PdfReader directamente
        # rompía con TypeError cuando pypdf no está instalado.
        text = normalize_text(self._extract_pdf_text(attachment))

        # ---------------------------------------------------------
        # CABECERA
        # ---------------------------------------------------------
        liquidation_match = re.search(r'LIQUIDACION\s+(\d+)', text)
        if not liquidation_match:
            raise UserError(_(
                'No se pudo detectar el número de liquidación BIND en %s.'
            ) % attachment.name)

        liquidation_number = liquidation_match.group(1)
        ref = 'DTO-%s' % liquidation_number

        header_match = re.search(
            r'(\d{2}/\d{2}/\d{4})\s+\$?\s*([\d\.,]+)\s+([\d\.,]+)%\s+\$?\s*([\d\.,]+)\s+(\d+)',
            text
        )

        if not header_match:
            raise UserError(_(
                'No se pudo leer la cabecera de la liquidación BIND en %s.'
            ) % attachment.name)

        invoice_date = self._parse_date_ar(header_match.group(1))

        if not invoice_date:
            raise UserError(_(
                'La fecha detectada en %s no es válida.\n\n'
                'Valor detectado: %s'
            ) % (attachment.name, header_match.group(1)))

        amount_acreditation = self._parse_amount_mixed(header_match.group(2))
        tna = self._parse_amount_mixed(header_match.group(3))
        amount_checks = self._parse_amount_mixed(header_match.group(4))
        check_qty = int(header_match.group(5))

        # ---------------------------------------------------------
        # IMPORTES
        # ---------------------------------------------------------
        interest_amount = _amount_required(
            text,
            r'TOTAL DE INTERESES DESCONTADOS\s+ARS\s+\$?\s*([\d\.,]+)',
            'Total de intereses descontados'
        )

        commission_vaco = _amount_required(
            text,
            r'BIND COMISION VACO\s+ARS\s+[\d\.,]+%\s+\$?\s*([\d\.,]+)',
            'BIND Comisión VACO'
        )

        commission_adm = _amount_required(
            text,
            r'BIND COM\. ADM DE VALORES\s+ARS\s+[\d\.,]+%\s+\$?\s*([\d\.,]+)',
            'BIND Com. Adm de Valores'
        )

        commission_rac = _amount_required(
            text,
            r'BIND COMISION RAC\s+ARS\s+[\d\.,]+%\s+\$?\s*([\d\.,]+)',
            'BIND Comisión RAC'
        )

        commission_total = commission_vaco + commission_adm + commission_rac

        # Se captura también la alícuota para aplicar la del PDF.
        iva_commission_rate, iva_commission_amount = _rate_and_amount_required(
            text,
            r'IVA SOBRE COMISIONES.{0,80}?ARS\s+([\d\.,]+)\s*%\s+\$?\s*([\d\.,]+)',
            'IVA sobre comisiones'
        )

        ley_25413_amount = _amount_required(
            text,
            r'IMPUESTO LEY 25413\s+ARS\s+[\d\.,]+%\s+\$?\s*([\d\.,]+)',
            'Impuesto Ley 25413'
        )

        stamp_amount = _amount_required(
            text,
            r'IMPUESTO DE SELLOS\s+ARS\s+[\d\.,]+%\s+\$?\s*([\d\.,]+)',
            'Impuesto de Sellos'
        )

        perception_iibb_amount = _amount_required(
            text,
            r'PERCEPCION DE INGRESOS BRUTOS\s+ARS\s+[\d\.,]+%\s+\$?\s*([\d\.,]+)',
            'Percepción de Ingresos Brutos'
        )

        iva_interest_rate, iva_interest_amount = _rate_and_amount_required(
            text,
            r'IVA SOBRE INTERESES\s+ARS\s+([\d\.,]+)\s*%\s+\$?\s*([\d\.,]+)',
            'IVA sobre intereses'
        )

        # ---------------------------------------------------------
        # VALIDAR DUPLICADO
        # ---------------------------------------------------------
        self._check_duplicated_move(ref, attachment.name)

        # ---------------------------------------------------------
        # CUENTAS
        # Ajustá códigos si en tu base tienen otro código.
        # ---------------------------------------------------------
        account_interest = self._find_account(
            code='5.6.1.01.040',
            name='Intereses por descuento de CHPD'
        )

        account_stamp = self._find_account(
            code='5.4.1.01.010',
            name='Impuestos Varios'
        )

        account_ley_25413 = self._find_account(
            code='1.1.4.05.050',
            name='Impuesto Ley 25413'
        )

        account_bind_bank = self._find_account(
            code='1.1.1.02.001',
            name='Banco Industrial'
        )

        # ---------------------------------------------------------
        # IMPUESTOS
        # Ajustá los nombres si tus impuestos se llaman distinto.
        # ---------------------------------------------------------
        # Cada IVA sale de la alícuota que declara el PDF. BIND trae dos
        # distintos: intereses al 10,5 % y comisiones al 21 %.
        tax_iva_interest = self._get_vat_tax_for_amount(
            attachment,
            iva_amount=iva_interest_amount,
            base_amount=interest_amount,
            declared_rate=iva_interest_rate,
            label=_('IVA sobre intereses'),
        )

        tax_iva_commission = self._get_vat_tax_for_amount(
            attachment,
            iva_amount=iva_commission_amount,
            base_amount=commission_total,
            declared_rate=iva_commission_rate,
            default_tax_name='IVA 21%',
            label=_('IVA sobre comisiones'),
        )

        tax_iibb = self._get_tax_by_name(
            'Percepción IIBB CABA Sufrida',
            required=False,
        )

        if not tax_iibb and perception_iibb_amount:
            # Sin el impuesto la percepción del PDF no se puede imputar
            # y la factura quedaría por debajo del total real.
            raise UserError(_(
                'La liquidación %s tiene una Percepción de Ingresos '
                'Brutos de %.2f pero no existe el impuesto de compra '
                '"Percepción IIBB CABA Sufrida" en la compañía "%s".'
            ) % (
                attachment.name,
                perception_iibb_amount,
                self.company_id.display_name,
            ))

        # ---------------------------------------------------------
        # LINEAS
        # ---------------------------------------------------------
        invoice_line_ids = []

        # Intereses
        interest_taxes = tax_iva_interest
        if tax_iibb:
            interest_taxes |= tax_iibb

        invoice_line_ids.append((0, 0, {
            'name': '',
            'account_id': account_interest.id,
            'quantity': 1.0,
            'price_unit': interest_amount,
            'tax_ids': [(6, 0, interest_taxes.ids)],
        }))

        # Comisiones agrupadas
        invoice_line_ids.append((0, 0, {
            'name': '',
            'account_id': account_interest.id,
            'quantity': 1.0,
            'price_unit': commission_total,
            'tax_ids': [(6, 0, tax_iva_commission.ids)],
        }))

        # Impuesto de Sellos
        invoice_line_ids.append((0, 0, {
            'name': '',
            'account_id': account_stamp.id,
            'quantity': 1.0,
            'price_unit': stamp_amount,
            'tax_ids': [(6, 0, [])],
        }))

        # Impuesto Ley 25413
        invoice_line_ids.append((0, 0, {
            'name': '',
            'account_id': account_ley_25413.id,
            'quantity': 1.0,
            'price_unit': ley_25413_amount,
            'tax_ids': [(6, 0, [])],
        }))

        # Monto acreditado Banco Industrial
        invoice_line_ids.append((0, 0, {
            'name': '',
            'account_id': account_bind_bank.id,
            'quantity': 1.0,
            'price_unit': amount_acreditation,
            'tax_ids': [(6, 0, [])],
        }))

        journal_id = self._get_journal_by_name('LIQ DESCUENTO CH')

        move_vals = {
            'move_type': 'in_invoice',
            'partner_id': self.partner_id.id,
            'company_id': self.company_id.id,
            'invoice_date': invoice_date,
            'date': invoice_date,
            'invoice_date_due': invoice_date,
            'ref': ref,
            'tna_porcent': tna,
            'invoice_line_ids': invoice_line_ids,
            'journal_id': journal_id.id,
        }

        move = self.env['account.move'].with_company(self.company_id).with_context(check_move_validity=False).create(move_vals)
        move = move.with_context(check_move_validity=False)
        move._recompute_dynamic_lines(recompute_all_taxes=True)
        # No tocar IVA 10.5%, ese lo calcula Odoo.
        self._force_tax_amount(move, tax_iibb, perception_iibb_amount)
        # Recalcula la línea de proveedor / cuenta a pagar.
        move._recompute_payment_terms_lines()
        # Último control.
        move._check_balanced()

        # Control de cierre contra el valor nominal de los cheques.
        # Va como advertencia y no como error porque la composición
        # exacta del total de BIND no está confirmada.
        currency = move.currency_id or self.company_id.currency_id

        if amount_checks and currency.compare_amounts(
            move.amount_total,
            amount_checks,
        ) != 0:
            _logger.warning(
                'BIND %s - El total de la factura (%.2f) no coincide con '
                'el valor nominal de los %s cheques (%.2f). '
                'Intereses: %.2f - Comisiones: %.2f - '
                'IVA comisiones: %.2f - IVA intereses: %.2f - '
                'Sellos: %.2f - Ley 25413: %.2f - '
                'Percepción IIBB: %.2f - Acreditado: %.2f',
                attachment.name,
                move.amount_total,
                check_qty,
                amount_checks,
                interest_amount,
                commission_total,
                iva_commission_amount,
                iva_interest_amount,
                stamp_amount,
                ley_25413_amount,
                perception_iibb_amount,
                amount_acreditation,
            )

        self._attach_settlement_pdf(attachment, move, 'bind_descuento')
        self.validation_payment_settlement(move)
        return move
    
    def _prepare_move_vals_bind_mav(self, data, journal_id):
        self.ensure_one()

        invoice_lines = []

        account_bind_bank = self._find_account(
            code='1.1.1.02.001',
            name='Banco Industrial'
        )
        account_intereses = self._find_account(
            code='4.1.1.01.001',
            name='Intereses por descuento de CHPD'
        )

        if data['total_importe_neto'] > 0:
            invoice_lines.append((0, 0, {
                'name': '',
                'account_id': account_bind_bank.id,
                'quantity': 1.0,
                'price_unit': data['total_importe_neto'],
                'tax_ids': [(6, 0, [])],
            }))
        if data['total_intereses'] > 0:
            invoice_lines.append((0, 0, {
                'name': '',
                'account_id': account_intereses.id,
                'quantity': 1.0,
                'price_unit': data['total_intereses'],
                'tax_ids': [(6, 0, [])],
            }))

        move_vals = {
            'move_type': 'in_invoice',
            'partner_id': self.partner_id.id,
            'company_id': self.company_id.id,
            'invoice_date': data['invoice_date'],
            'date': data['invoice_date'],
            'invoice_date_due': data['invoice_date'],
            # data['ref'] identifica la secuencia (DD inicial-DD final).
            # Con la referencia fija todas las facturas MAV quedaban con
            # la misma ref y no había forma de detectar duplicados.
            'ref': data.get('ref') or 'BIND MAV',
            'invoice_line_ids': invoice_lines,
            'tna_porcent': data['tna'],
            'journal_id': journal_id.id,
        }
        return move_vals
    
    def _extract_bind_mav_common_data(self, attachment, text):
        """
        Extrae y valida:
        - Fecha de liquidación.
        - T.N.A.

        Tolera texto intercalado por pypdf entre el encabezado
        y los valores.
        """
        self.ensure_one()

        text_normalized = normalize_text(text)

        date_pattern = r'\d{2}[/-]\d{2}[/-]\d{4}'

        liquidation_date_raw = False

        # ---------------------------------------------------------
        # MÉTODO PRINCIPAL
        #
        # Localiza el encabezado:
        # COMITENTE F.OPERACION F.LIQUIDACION NUMERO
        #
        # Luego busca las primeras dos fechas cercanas:
        # Primera fecha  = F. Operación
        # Segunda fecha  = F. Liquidación
        # ---------------------------------------------------------
        header_match = re.search(
            r'COMITENTE'
            r'.{0,80}?'
            r'F\.?\s*OPERACION'
            r'.{0,80}?'
            r'F\.?\s*LIQUIDACION'
            r'.{0,80}?'
            r'NUMERO',
            text_normalized,
            re.IGNORECASE | re.DOTALL,
        )

        if header_match:
            # Tomamos solamente un bloque cercano al encabezado.
            header_block = text_normalized[
                header_match.end():
                header_match.end() + 500
            ]

            header_dates = re.findall(
                date_pattern,
                header_block,
                re.IGNORECASE,
            )

            if len(header_dates) >= 2:
                # Primera fecha: operación.
                # Segunda fecha: liquidación.
                liquidation_date_raw = header_dates[1]

        # ---------------------------------------------------------
        # RESPALDO 1
        #
        # Busca:
        # 234047 24/06/2026 25/06/2026 00056782
        #
        # Permite texto intercalado antes del número de comitente.
        # ---------------------------------------------------------
        if not liquidation_date_raw:
            row_match = re.search(
                r'\b\d{4,}\b'
                r'\s+'
                r'(' + date_pattern + r')'
                r'\s+'
                r'(' + date_pattern + r')'
                r'\s+'
                r'\d{4,}\b',
                text_normalized,
                re.IGNORECASE | re.DOTALL,
            )

            if row_match:
                liquidation_date_raw = row_match.group(2)

        # ---------------------------------------------------------
        # RESPALDO 2
        #
        # Algunos extractores pueden dejar:
        # F.LIQUIDACION 25/06/2026
        # ---------------------------------------------------------
        if not liquidation_date_raw:
            liquidation_date_raw = self._regex_value(
                text_normalized,
                [
                    r'F\.?\s*LIQUIDACION'
                    r'\s*:?\s*'
                    r'(' + date_pattern + r')',
                ],
            )

        if not liquidation_date_raw:
            # Mostrar una porción del texto para facilitar diagnóstico.
            header_debug = ''

            header_position = text_normalized.find('COMITENTE')

            if header_position >= 0:
                header_debug = text_normalized[
                    header_position:
                    header_position + 700
                ]
            else:
                header_debug = text_normalized[:700]

            raise UserError(_(
                'No se pudo detectar la Fecha de Liquidación '
                'en el archivo "%s".\n\n'
                'Texto del encabezado detectado:\n%s'
            ) % (
                attachment.name,
                header_debug,
            ))

        liquidation_date = self._parse_date_ar(
            liquidation_date_raw
        )

        if not liquidation_date:
            raise UserError(_(
                'La Fecha de Liquidación detectada en "%s" '
                'no es válida.\n\n'
                'Valor detectado: %s'
            ) % (
                attachment.name,
                liquidation_date_raw,
            ))

        # ---------------------------------------------------------
        # T.N.A.
        #
        # Ejemplo:
        # Operacion: Venta MAV T.N.A.: 19.9900
        # ---------------------------------------------------------
        tna_raw = self._regex_value(
            text_normalized,
            [
                r'T\.?\s*N\.?\s*A\.?'
                r'\s*:?\s*'
                r'([\d\.,]+)',
            ],
        )

        if not tna_raw:
            raise UserError(_(
                'No se pudo detectar la T.N.A. '
                'en el archivo "%s".'
            ) % attachment.name)

        tna = self._parse_amount_mixed(tna_raw)

        if tna <= 0:
            raise UserError(_(
                'La T.N.A. detectada en "%s" no es válida.\n\n'
                'Valor detectado: %s'
            ) % (
                attachment.name,
                tna_raw,
            ))

        _logger.info(
            'BIND MAV - Datos comunes extraídos - '
            'Archivo: %s - '
            'Fecha liquidación: %s - '
            'TNA: %.4f',
            attachment.name,
            liquidation_date.strftime('%d/%m/%Y'),
            tna,
        )

        return {
            'invoice_date': liquidation_date,
            'tna': round(tna, 4),
        }
        
    def _search_zip(self, max_sequence_gap=10):
        """
        Abre los ZIP y divide los PDF en secuencias según el número DD.

        Ejemplo con max_sequence_gap=10:

            DD058249
            DD058250
            DD058252   -> misma secuencia, falta solamente un número

            DD061420   -> nueva secuencia por diferencia alta

        Para exigir secuencia estrictamente consecutiva, usar:
            max_sequence_gap=1
        """
        self.ensure_one()

        zip_attachments = self.attachment_ids.filtered(
            lambda att:
                att.name
                and att.name.lower().endswith('.zip')
        )

        if not zip_attachments:
            raise UserError(_('No se adjuntó ningún archivo ZIP.'))

        sequences = []
        attachments_without_dd = self.env['ir.attachment']
        duplicated_dd_filenames = []
        sequence_index = 1

        for zip_attachment in zip_attachments:
            if not zip_attachment.datas:
                raise UserError(_(
                    'El archivo ZIP "%s" está vacío.'
                ) % zip_attachment.name)

            try:
                zip_bytes = base64.b64decode(zip_attachment.datas)

                with zipfile.ZipFile(
                    BytesIO(zip_bytes),
                    mode='r'
                ) as zip_file:

                    pdf_items = []

                    for file_info in zip_file.infolist():
                        if file_info.is_dir():
                            continue

                        if not file_info.filename.lower().endswith('.pdf'):
                            continue

                        pdf_filename = (
                            file_info.filename
                            .replace('\\', '/')
                            .split('/')[-1]
                        )

                        pdf_bytes = zip_file.read(file_info)

                        if not pdf_bytes:
                            raise UserError(_(
                                'El archivo PDF "%s" está vacío.'
                            ) % pdf_filename)

                        pdf_attachment = self.env[
                            'ir.attachment'
                        ].create({
                            'name': pdf_filename,
                            'datas': base64.b64encode(pdf_bytes),
                            'type': 'binary',
                            'mimetype': 'application/pdf',
                            'res_model': self._name,
                            'res_id': self.id,
                        })

                        dd_match = re.search(
                            r'DD\s*0*(\d+)(?=\.pdf$)',
                            pdf_filename,
                            re.IGNORECASE,
                        )

                        if not dd_match:
                            attachments_without_dd |= pdf_attachment

                            _logger.warning(
                                'PDF sin número DD: %s',
                                pdf_filename,
                            )
                            continue

                        pdf_items.append({
                            'filename': pdf_filename,
                            'dd_number': int(dd_match.group(1)),
                            'attachment': pdf_attachment,
                            'zip_name': zip_attachment.name,
                        })

                    if not pdf_items:
                        _logger.warning(
                            'El ZIP %s no contiene PDF con número DD.',
                            zip_attachment.name,
                        )
                        continue

                    # Orden numérico por DD.
                    pdf_items.sort(
                        key=lambda item: (
                            item['dd_number'],
                            item['filename'],
                        )
                    )

                    # -------------------------------------------------
                    # CREAR TODAS LAS SECUENCIAS
                    # -------------------------------------------------
                    groups = []
                    current_group = []

                    for pdf_item in pdf_items:
                        if not current_group:
                            current_group = [pdf_item]
                            continue

                        previous_dd = current_group[-1]['dd_number']
                        current_dd = pdf_item['dd_number']
                        gap = current_dd - previous_dd

                        # gap 0: el mismo DD aparece dos veces en el ZIP.
                        # Agregarlo a la secuencia sumaría sus importes
                        # por duplicado, así que se descarta.
                        if gap == 0:
                            duplicated_dd_filenames.append(
                                pdf_item['filename']
                            )

                            _logger.warning(
                                'BIND MAV - Número DD duplicado, se '
                                'descarta el PDF: %s',
                                pdf_item['filename'],
                            )
                            continue

                        # gap <= límite: misma secuencia.
                        if gap <= max_sequence_gap:
                            current_group.append(pdf_item)
                        else:
                            groups.append(current_group)
                            current_group = [pdf_item]

                    if current_group:
                        groups.append(current_group)

                    # -------------------------------------------------
                    # CONVERTIR CADA GRUPO EN UNA SECUENCIA
                    # -------------------------------------------------
                    for group in groups:
                        group_attachments = self.env['ir.attachment']

                        for pdf_item in group:
                            group_attachments |= pdf_item['attachment']

                        sequence_name = 'secuencia_%s' % sequence_index

                        sequence = {
                            'name': sequence_name,
                            'zip_name': zip_attachment.name,
                            'start_dd': group[0]['dd_number'],
                            'end_dd': group[-1]['dd_number'],
                            'dd_numbers': [
                                item['dd_number']
                                for item in group
                            ],
                            'attachments': group_attachments,
                        }

                        sequences.append(sequence)

                        _logger.info(
                            'BIND MAV - %s - ZIP: %s - '
                            'DD inicial: %s - DD final: %s - '
                            'Cantidad PDF: %s',
                            sequence_name,
                            zip_attachment.name,
                            sequence['start_dd'],
                            sequence['end_dd'],
                            len(group_attachments),
                        )

                        sequence_index += 1

            except zipfile.BadZipFile:
                raise UserError(_(
                    'El archivo "%s" no es un ZIP válido o está dañado.'
                ) % zip_attachment.name)

            except RuntimeError as error:
                raise UserError(_(
                    'No se pudo abrir el ZIP "%s". '
                    'Puede estar protegido con contraseña.\n\n%s'
                ) % (
                    zip_attachment.name,
                    error,
                ))

        if not sequences:
            raise UserError(_(
                'No se encontraron secuencias de PDF con número DD.'
            ))

        return {
            'sequences': sequences,
            'attachments_without_dd': attachments_without_dd,
            'duplicated_dd_filenames': duplicated_dd_filenames,
        }
        
    def _extract_bind_mav_pdf_data(self, attachment):
        self.ensure_one()
        currency = self.company_id.currency_id
        text = self._extract_pdf_text(attachment)
        common_data = self._extract_bind_mav_common_data(attachment, text)

        # ---------------------------------------------------------
        # VALOR NOMINAL
        # ---------------------------------------------------------
        valor_nominal_raw = self._regex_value(text, [
            r'V\s*/\s*N\s*:?\s*\$?\s*([\d\.,]+)',
            r'([\d\.,]+)\s+[\d\.,]+\s+'
            r'ARANCEL\s+[\d\.,]+\s*%\s*P\.?\s*A\.?',
        ])

        if not valor_nominal_raw:
            raise UserError(_(
                'No se pudo detectar el Valor Nominal/V.N. '
                'en el archivo "%s".'
            ) % attachment.name)

        valor_nominal = currency.round(
            self._parse_amount_mixed(valor_nominal_raw)
        )

        # ---------------------------------------------------------
        # IMPORTE NETO
        # ---------------------------------------------------------
        importe_neto_raw = self._regex_value(text, [
            r'IMPORTE\s+NETO\s*:?\s*'
            r'(?:ARS\s*)?\$?\s*([\d\.,]+)',
        ])

        if not importe_neto_raw:
            raise UserError(_(
                'No se pudo detectar el Importe Neto '
                'en el archivo "%s".'
            ) % attachment.name)

        importe_neto = currency.round(
            self._parse_amount_mixed(importe_neto_raw)
        )

        intereses = currency.round(
            valor_nominal - importe_neto
        )

        if intereses < 0:
            raise UserError(_(
                'El Importe Neto es superior al Valor Nominal '
                'en el archivo "%s".\n\n'
                'Valor nominal: %.2f\n'
                'Importe neto: %.2f'
            ) % (
                attachment.name,
                valor_nominal,
                importe_neto,
            ))

        return {
            'attachment': attachment,
            'name': attachment.name,
            'invoice_date': common_data['invoice_date'],
            'tna': common_data['tna'],
            'valor_nominal': valor_nominal,
            'importe_neto': importe_neto,
            'intereses': intereses,
        }
        
    def _get_bind_mav_sequence_data(self, sequence):
        """
        Calcula los totales de una sola secuencia.

        Dentro de la secuencia valida que:
        - Todos los PDF tengan la misma fecha de liquidación.
        - Todos los PDF tengan la misma TNA.
        """
        self.ensure_one()

        currency = self.company_id.currency_id
        attachments = sequence['attachments']

        if not attachments:
            raise UserError(_(
                'La secuencia "%s" no contiene archivos PDF.'
            ) % sequence['name'])

        common_invoice_date = False
        common_tna = False

        total_importe_neto = 0.0
        total_intereses = 0.0
        total_valor_nominal = 0.0
        pdf_details = []

        for attachment in attachments.sorted(
            key=lambda att: att.name or ''
        ):
            pdf_data = self._extract_bind_mav_pdf_data(
                attachment
            )

            invoice_date = pdf_data['invoice_date']
            tna = pdf_data['tna']

            # -----------------------------------------------------
            # FECHA COMÚN DE LA SECUENCIA
            # -----------------------------------------------------
            if not common_invoice_date:
                common_invoice_date = invoice_date

            elif invoice_date != common_invoice_date:
                raise UserError(_(
                    'Los PDF de "%s" no tienen la misma '
                    'Fecha de Liquidación.\n\n'
                    'Fecha esperada: %s\n'
                    'Archivo diferente: %s\n'
                    'Fecha encontrada: %s'
                ) % (
                    sequence['name'],
                    common_invoice_date.strftime('%d/%m/%Y'),
                    attachment.name,
                    invoice_date.strftime('%d/%m/%Y'),
                ))

            # -----------------------------------------------------
            # TNA COMÚN DE LA SECUENCIA
            # -----------------------------------------------------
            if common_tna is False:
                common_tna = tna

            elif float_compare(
                tna,
                common_tna,
                precision_digits=4,
            ) != 0:
                raise UserError(_(
                    'Los PDF de "%s" no tienen la misma T.N.A.\n\n'
                    'T.N.A. esperada: %.4f%%\n'
                    'Archivo diferente: %s\n'
                    'T.N.A. encontrada: %.4f%%'
                ) % (
                    sequence['name'],
                    common_tna,
                    attachment.name,
                    tna,
                ))

            total_importe_neto += pdf_data['importe_neto']
            total_intereses += pdf_data['intereses']
            total_valor_nominal += pdf_data['valor_nominal']

            pdf_details.append(pdf_data)

        total_importe_neto = currency.round(
            total_importe_neto
        )

        total_intereses = currency.round(
            total_intereses
        )

        total_valor_nominal = currency.round(
            total_valor_nominal
        )

        _logger.info(
            'BIND MAV - %s calculada - '
            'DD%s a DD%s - '
            'Total nominal: %.2f - '
            'Total neto: %.2f - '
            'Total intereses: %.2f',
            sequence['name'],
            sequence['start_dd'],
            sequence['end_dd'],
            total_valor_nominal,
            total_importe_neto,
            total_intereses,
        )

        return {
            'sequence_name': sequence['name'],
            'start_dd': sequence['start_dd'],
            'end_dd': sequence['end_dd'],
            'dd_numbers': sequence['dd_numbers'],
            'attachments': attachments,
            'pdf_details': pdf_details,

            'invoice_date': common_invoice_date,
            'tna': common_tna,

            'total_importe_neto': total_importe_neto,
            'total_intereses': total_intereses,

            # Este es el monto que actualmente comparás
            # contra x_payments_amount.
            'total_valor_nominal': total_valor_nominal,

            # Mantener compatibilidad con tu código actual.
            'total_neto': total_valor_nominal,

            'payment_group': self.env['account.payment.group'],
        }
        
    def _match_bind_mav_sequences_with_payments(self, sequence_data_list):
        """
        Relaciona cada secuencia con una sola Orden de Pago.

        Reglas:
        - Una secuencia puede utilizar una sola O.P.
        - Una O.P. puede utilizarse una sola vez.
        - Las diferencias no generan UserError.
        - Se devuelven mensajes de advertencia.
        """
        self.ensure_one()

        if not self.account_payment_group_ids:
            raise UserError(_(
                'Debe seleccionar al menos una Orden de Pago.'
            ))

        currency = self.company_id.currency_id

        available_payment_groups = (
            self.account_payment_group_ids.sorted(
                key=lambda payment_group: payment_group.id
            )
        )

        notifications = []

        for sequence_data in sequence_data_list:
            sequence_amount = sequence_data[
                'total_valor_nominal'
            ]

            candidates = available_payment_groups.filtered(
                lambda payment_group:
                    currency.compare_amounts(
                        payment_group.x_payments_amount or 0.0,
                        sequence_amount,
                    ) == 0
            )

            if candidates:
                # Usa una sola O.P.
                payment_group = candidates[:1]

                sequence_data['payment_group'] = payment_group

                # La O.P. ya no puede utilizarse para otra secuencia.
                available_payment_groups = (
                    available_payment_groups - payment_group
                )

                _logger.info(
                    'BIND MAV - %s coincide con O.P. %s - '
                    'Monto: %.2f',
                    sequence_data['sequence_name'],
                    payment_group.display_name,
                    sequence_amount,
                )

            else:
                sequence_data['payment_group'] = self.env[
                    'account.payment.group'
                ]

                notifications.append(
                    _(
                        '%s — DD%06d a DD%06d — '
                        'Total: %s %.2f — '
                        'No coincide con ninguna Orden de Pago.'
                    ) % (
                        sequence_data['sequence_name'],
                        sequence_data['start_dd'],
                        sequence_data['end_dd'],
                        currency.symbol or '$',
                        sequence_amount,
                    )
                )

                _logger.warning(
                    'BIND MAV - %s sin Orden de Pago coincidente. '
                    'Monto: %.2f',
                    sequence_data['sequence_name'],
                    sequence_amount,
                )

        # Órdenes seleccionadas que no fueron utilizadas.
        for payment_group in available_payment_groups:
            notifications.append(
                _(
                    'La Orden de Pago "%s" por %s %.2f '
                    'no coincide con ninguna secuencia.'
                ) % (
                    payment_group.display_name,
                    currency.symbol or '$',
                    payment_group.x_payments_amount or 0.0,
                )
            )

        return sequence_data_list, notifications
    
    def _parse_bind_descuento_mav(self, attachment=False):
        self.ensure_one()

        zip_data = self._search_zip(
            max_sequence_gap=10
        )

        sequences = zip_data['sequences']

        # PDFs que venían en el ZIP pero no entraron en ninguna
        # secuencia. Antes solo quedaban en el log y el usuario no se
        # enteraba de que se habían salteado.
        skipped_notifications = [
            _('El archivo "%s" no tiene número DD y no se procesó.')
            % skipped.name
            for skipped in zip_data['attachments_without_dd']
        ]

        skipped_notifications += [
            _('El archivo "%s" tiene un número DD repetido y no se procesó.')
            % filename
            for filename in zip_data['duplicated_dd_filenames']
        ]

        sequence_data_list = []

        for sequence in sequences:
            sequence_data = self._get_bind_mav_sequence_data(
                sequence
            )

            sequence_data_list.append(sequence_data)

        sequence_data_list, notifications = (
            self._match_bind_mav_sequences_with_payments(
                sequence_data_list
            )
        )

        notifications = skipped_notifications + notifications

        journal = self._get_journal_by_name(
            'LIQ DESCUENTO CH'
        )

        created_moves = self.env['account.move']

        for data in sequence_data_list:
            payment_group = data['payment_group']

            data['ref'] = 'BIND MAV'

            #self._check_duplicated_move(data['ref'])

            move_vals = self._prepare_move_vals_bind_mav(
                data,
                journal,
            )

            move = (
                self.env['account.move']
                .with_company(self.company_id)
                .with_context(check_move_validity=False)
                .create(move_vals)
            )

            move = move.with_context(
                check_move_validity=False
            )

            move._recompute_dynamic_lines(
                recompute_all_taxes=True
            )

            move._recompute_payment_terms_lines()
            move._check_balanced()

            # Adjuntar los PDF de esta secuencia a su factura.
            # Acá NO se renombran: una factura MAV agrupa muchos PDF y
            # el nombre original (DD######) es lo que permite rastrear
            # cada uno dentro de la secuencia.
            for pdf_attachment in data['attachments']:
                pdf_attachment.copy({
                    'res_model': 'account.move',
                    'res_id': move.id,
                })

            # Vincular la O.P., solamente si account.move
            # posee ese campo.
            if (
                payment_group
                and 'account_payment_group_id' in move._fields
            ):
                move.account_payment_group_id = payment_group.id

            if 'is_payment_settlement' in move._fields:
                move.is_payment_settlement = bool(
                    payment_group
                )

            if payment_group:
                move.message_post(
                    body=_(
                        'Secuencia DD%06d-DD%06d vinculada '
                        'a la Orden de Pago %s.'
                    ) % (
                        data['start_dd'],
                        data['end_dd'],
                        payment_group.display_name,
                    )
                )
            else:
                move.message_post(
                    body=_(
                        'No se encontró una Orden de Pago '
                        'que coincida con el total de esta secuencia.'
                    )
                )

            created_moves |= move

        return created_moves, notifications
    
    def action_import_invoice_settlement(self):
        self.ensure_one()

        if not self.attachment_ids:
            raise UserError(_(
                'Por favor, seleccione al menos un archivo.'
            ))

        code, config = self._get_liquidation_provider_config(
            self.partner_id
        )

        if not code:
            raise UserError(_(
                'El proveedor "%s" no está configurado.'
            ) % self.partner_id.display_name)

        created_moves = self.env['account.move']
        notifications = []
        download_ids = []

        # Los parsers acumulan acá sus advertencias y los PDF que
        # renombraron, para poder ofrecerlos en descarga al final.
        wizard = self.with_context(
            settlement_notifications=notifications,
            settlement_downloads=download_ids,
        )

        # ---------------------------------------------------------
        # BIND MAV: procesar todos los ZIP una sola vez
        # ---------------------------------------------------------
        if code == 'bind_descuento' and self.is_mav:
            moves, mav_notifications = (
                wizard._parse_bind_descuento_mav()
            )

            created_moves |= moves
            notifications.extend(mav_notifications)

        else:
            parser_method_name = config.get('parser')
            parser_method = getattr(
                wizard,
                parser_method_name,
                False,
            )

            if not parser_method:
                raise UserError(_(
                    'No existe el método parser "%s".'
                ) % parser_method_name)

            # Primero se crean todas las facturas y recién después se
            # cruzan con las O.P. El cruce no puede hacerse archivo por
            # archivo: varias liquidaciones pueden haberse pagado con
            # una sola orden, y eso solo se ve con el lote completo.
            entries = []

            for attachment in wizard.attachment_ids:
                notifications_mark = len(notifications)
                downloads_mark = len(download_ids)

                move = parser_method(attachment)

                # Las advertencias y el PDF de este archivo se guardan
                # aparte: si la factura termina descartada no tienen que
                # aparecer en el resumen final.
                entry_notifications = notifications[notifications_mark:]
                entry_downloads = download_ids[downloads_mark:]

                del notifications[notifications_mark:]
                del download_ids[downloads_mark:]

                if not move:
                    continue

                entries.append({
                    'move': move,
                    'attachment': attachment,
                    'notifications': entry_notifications,
                    'downloads': entry_downloads,
                })

            matched, unmatched, match_notifications = (
                wizard._match_entries_with_payment_groups(entries)
            )

            # Las facturas que no cruzan con ninguna O.P. no se importan.
            for entry in unmatched:
                notifications.append(
                    wizard._describe_unmatched_entry(entry, unmatched)
                )

            if unmatched:
                discarded_moves = self.env['account.move']

                for entry in unmatched:
                    discarded_moves |= entry['move']

                # unlink borra también los adjuntos del asiento.
                discarded_moves.unlink()

            for entry in matched:
                created_moves |= entry['move']
                notifications.extend(entry['notifications'])
                download_ids.extend(entry['downloads'])

            notifications.extend(match_notifications)

        # 'views' explícito: el webclient hace un spread sobre
        # action.views y con una acción armada a mano, que solo trae
        # view_mode, rompe con "action.views is not iterable".
        move_action = {
            'type': 'ir.actions.act_window',
            'name': _('Facturas creadas'),
            'res_model': 'account.move',
            'view_mode': 'tree,form',
            'views': [(False, 'list'), (False, 'form')],
            'domain': [('id', 'in', created_moves.ids)],
            'context': {'create': False},
            'target': 'current',
        }

        # Con una sola factura conviene abrir directamente el formulario.
        if len(created_moves) == 1:
            move_action.update({
                'view_mode': 'form',
                'views': [(False, 'form')],
                'res_id': created_moves.id,
            })

        # La cadena queda: alerta -> descarga del PDF -> factura.
        # La descarga va como client action justamente para no cortarla:
        # baja el archivo y devuelve la acción siguiente.
        #
        # En MAV no se arma descarga porque los adjuntos conservan su
        # nombre original y son varios por factura.
        final_action = move_action if created_moves else False

        download_action = self._build_download_action(
            download_ids,
            next_action=final_action,
        )

        next_action = download_action or final_action

        if notifications:
            params = {
                'title': (
                    _('Importación completada con observaciones')
                    if created_moves
                    else _('No se importó ninguna factura')
                ),
                # Viñeta además del salto de línea: el widget de
                # notificación escapa el HTML y colapsa los \n, así que
                # sin el separador los mensajes quedan pegados.
                'message': '\n'.join(
                    '• %s' % message for message in notifications
                ),
                'type': 'warning',
                'sticky': True,
            }

            if next_action:
                params['next'] = next_action

            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': params,
            }

        return next_action or move_action