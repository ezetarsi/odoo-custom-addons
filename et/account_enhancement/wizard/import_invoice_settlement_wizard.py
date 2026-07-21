# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError
import re, unicodedata, logging, base64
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


LIQUIDATION_PROVIDERS = {
    'afip_aduana': {
        'label': 'AFIP ADUANA',
        'aliases': ['AFIP ADUANA'],
        'parser': '_parse_afip_aduana',
    },
    'arca_aduana': {
        'label': 'ARCA ADUANA',
        'aliases': ['ARCA ADUANA'],
        'parser': '_parse_arca_aduana',
    },
    'allaria_descuento': {
        'label': 'ALLARIA DESCUENTO',
        'aliases': ['ALLARIA DESCUENTO', 'ALLARIA'],
        'parser': '_parse_allaria_descuento',
    },
    'bind_descuento': {
        'label': 'BIND DESCUENTO',
        'aliases': ['BIND DESCUENTO', 'BANCO BIND', 'BIND'],
        'parser': '_parse_bind_descuento',
    },
    'credicoop_descuento': {
        'label': 'CREDICOOP DESCUENTO',
        'aliases': ['CREDICOOP DESCUENTO', 'BANCO CREDICOOP', 'CREDICOOP'],
        'parser': '_parse_credicoop_descuento',
    },
    'itau_descuento': {
        'label': 'ITAU DESCUENTO',
        'aliases': ['ITAU DESCUENTO', 'ITAÚ DESCUENTO', 'ITAU', 'ITAÚ'],
        'parser': '_parse_itau_descuento',
    },
    'macro_descuento': {
        'label': 'MACRO DESCUENTO',
        'aliases': ['MACRO DESCUENTO', 'BANCO MACRO', 'MACRO'],
        'parser': '_parse_macro_descuento',
    },
    'nacion_descuento': {
        'label': 'NACION DESCUENTO',
        'aliases': ['NACION DESCUENTO', 'NACIÓN DESCUENTO', 'BANCO NACION', 'BANCO NACIÓN'],
        'parser': '_parse_nacion_descuento',
    },
    'provincia_descuento': {
        'label': 'PROVINCIA DESCUENTO',
        'aliases': ['PROVINCIA DESCUENTO', 'BANCO PROVINCIA'],
        'parser': '_parse_provincia_descuento',
    },
    'santander_descuento': {
        'label': 'SANTANDER DESCUENTO',
        'aliases': ['SANTANDER DESCUENTO', 'BANCO SANTANDER', 'SANTANDER'],
        'parser': '_parse_santander_descuento',
    },
    'supervielle_descuento': {
        'label': 'SUPERVIELLE DESCUENTO',
        'aliases': ['SUPERVIELLE DESCUENTO', 'BANCO SUPERVIELLE', 'SUPERVIELLE'],
        'parser': '_parse_supervielle_descuento',
    },
}


LIQUIDATION_PROVIDER_SELECTION = [
    (key, data['label'])
    for key, data in LIQUIDATION_PROVIDERS.items()
]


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
    account_payment_group_id = fields.Many2one('account.payment.group', string='O. P.', help='Grupo de pagos al que se asociará la factura generada.')
    account_payment_group_ids = fields.Many2many('account.payment.group', string='O. P.', help='Grupos de pagos al que se asociará la factura generada.') 
    is_mav = fields.Boolean(string='MAV', help='Indica si la liquidación es de tipo MAV.')
    validate = fields.Boolean(string='Validar BIN', compute='_compute_validate')
    
    @api.onchange('partner_id', 'company_id')    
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
            record.account_payment_group_id = False
            if record.partner_id and record.company_id:
                domain = [
                    ('partner_id', '=', record.partner_id.id),
                    ('company_id', '=', record.company_id.id),
                    ('state', 'in', ['confirmed', 'posted']),
                ]
                
                return {
                    'domain': {
                        'account_payment_group_ids': domain,
                        'account_payment_group_id': domain,
                    }
                }
    
    def _get_liquidation_provider_config(self, partner):
        if not partner:
            return False, False

        partner_name = normalize_text(partner.name)
        for code, config in LIQUIDATION_PROVIDERS.items():
            for alias in config.get('aliases', []):
                alias_norm = normalize_text(alias)

                if partner_name == alias_norm:
                    return code, config

                if alias_norm and alias_norm in partner_name:
                    return code, config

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
    def _parse_amount_mixed(self, value):
        if not value:
            return 0.0

        value = str(value).strip()
        value = value.replace('$', '')
        value = value.replace('%', '')
        value = value.replace(' ', '')

        # Caso Macro: 20,641,319.23
        if ',' in value and '.' in value and value.rfind('.') > value.rfind(','):
            value = value.replace(',', '')

        # Caso Argentina: 20.641.319,23
        elif ',' in value and '.' in value and value.rfind(',') > value.rfind('.'):
            value = value.replace('.', '').replace(',', '.')

        # Caso decimal con coma: 1234,56
        elif ',' in value:
            value = value.replace(',', '.')

        try:
            return float(value)
        except Exception:
            return 0.0

    def _force_tax_amount(self, move, tax, amount):
        self.ensure_one()

        if not amount:
            return

        tax_line = move.line_ids.filtered(lambda l: l.tax_line_id.id == tax.id)

        if not tax_line:
            raise UserError(_(
                'No se encontró la línea de impuesto "%s" en la factura %s.'
            ) % (tax.name, move.display_name))

        if len(tax_line) > 1:
            tax_line = tax_line[0]

        amount = abs(amount)

        vals = {
            'debit': amount,
            'credit': 0.0,
        }

        if move.currency_id == move.company_currency_id:
            vals['amount_currency'] = amount
        else:
            vals['amount_currency'] = amount

        tax_line.with_context(check_move_validity=False).write(vals)    

    def _get_tax_by_name(self, tax_name):
        tax = self.env['account.tax'].search([
            ('name', '=ilike', tax_name),
            ('company_id', '=', self.company_id.id),
        ], limit=1)

        if not tax:
            raise UserError(_('No se encontró el impuesto "%s".') % tax_name)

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

    def _parse_afip_aduana(self, attachment):
        self.ensure_one()
        _logger.info('Importando liquidación AFIP ADUANA')
        return True

    def _parse_arca_aduana(self, attachment):
        self.ensure_one()
        _logger.info('Importando liquidación ARCA ADUANA')
        return True

    def _parse_allaria_descuento(self, attachment):
        self.ensure_one()
        _logger.info('Importando liquidación ALLARIA DESCUENTO')
        return True

    def _parse_bind_descuento(self, attachment):
        self.ensure_one()
        if self.is_mav:
            return self._parse_bind_descuento_mav(attachment)
        else:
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
        
        iva_percepcion_raw = self._regex_value(text, [
            r'IVA Percepci[oó]n RG 2408:\s*\$?\s*([\d\.,]+)',
        ])
        
        percepcion_agip_raw = self._regex_value(text, [
            r'Perc.Ing.Br.CABA:\s*\$?\s*([\d\.,]+)',
        ])

        invoice_date = self._parse_date_ar(invoice_date_raw)
        tasa = self._parse_amount_ar(tasa_raw)
        sellos = self._parse_amount_ar(sellos_raw)
        intereses = self._parse_amount_ar(intereses_raw)
        neto_acreditar = self._parse_amount_ar(neto_acreditar_raw)
        iva_percepcion = self._parse_amount_ar(iva_percepcion_raw)
        percepcion_agip = self._parse_amount_ar(percepcion_agip_raw)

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
        journal_id = self._get_journal_by_name('LIQ DESCUENTO CH')
        account_intereses = self._get_account_by_name('Intereses por descuento de CHPD')
        account_banco = self._get_account_by_name('Banco Credicoop CC $')
        account_impuestos = self._get_account_by_name('Impuestos Varios')
        tax_iva_105 = self._get_tax_by_name('IVA 10.5%')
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
                    tax_iva_105.id,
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
        attachment.copy({
            'res_model': 'account.move',
            'res_id': move.id,
        })
        self.validation_payment_settlement(move)
        return move
    
    def _parse_macro_descuento(self, attachment):
        self.ensure_one()
        text = self._extract_pdf_text(attachment)
        amount_pattern = r'(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}'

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

        iva_105_raw = self._regex_value(text, [
            rf'IVA\s+Base\s*:\s*({amount_pattern})',
            rf'Base\s+Imponible\s+10[.,]500\s*%\s*({amount_pattern})',
        ])

        percepcion_iibb_raw = self._regex_value(text, [
            rf'Percepci[oó]n\s+de\s+IIBB\s+de\s+la\s+Ciudad\s+'
            rf'A\.?\s+de\s+Bs\.?\s*As\.?\s*({amount_pattern})',

            rf'Percepci[oó]n\s+de\s+IIBB.*?({amount_pattern})',
        ])

        sellos_raw = self._regex_value(text, [
            rf'Sellos\s+de\s+Ciudad\s+Autonoma\s+de\s+Buenos\s+Aires'
            rf'\s*({amount_pattern})',

            rf'Sellos\s+de\s+Ciudad\s+Aut[oó]noma\s+de\s+Buenos\s+Aires'
            rf'\s*({amount_pattern})',

            rf'Sellos.*?Buenos\s+Aires\s*({amount_pattern})',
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

        # El neto liquidado normalmente es el importe más alto
        # del resumen.
        if summary_values:
            neto_liquidado = max(summary_values)
            summary_values.remove(neto_liquidado)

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

        # Cualquier importe restante menor al neto corresponde,
        # normalmente, a la percepción de IVA.
        if summary_values:
            positive_values = [
                value
                for value in summary_values
                if value > 0
            ]

            if positive_values:
                iva_percepcion_pdf = min(positive_values)

        # ==========================================================
        # RESPALDO MATEMÁTICO PARA PERCEPCIÓN IVA
        #
        # Liquidado antes de impuestos
        # - Neto liquidado
        # - IVA 10,5%
        # - Otros impuestos
        # = Percepción IVA
        # ==========================================================

        if (
            not iva_percepcion_pdf
            and liquidado_antes_impuestos
            and neto_liquidado
        ):
            residual_iva_percepcion = round(
                liquidado_antes_impuestos
                - neto_liquidado
                - iva_105_pdf
                - otros_impuestos_pdf,
                2
            )

            if residual_iva_percepcion > 0.01:
                iva_percepcion_pdf = residual_iva_percepcion

        # ==========================================================
        # RESPALDO PARA NETO LIQUIDADO
        # ==========================================================

        if not neto_liquidado and liquidado_antes_impuestos:
            neto_liquidado = round(
                liquidado_antes_impuestos
                - iva_105_pdf
                - iva_percepcion_pdf
                - otros_impuestos_pdf,
                2
            )

        # Segundo respaldo usando el total de la factura.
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

        existing_move = self.env['account.move'].search([
            ('move_type', '=', 'in_invoice'),
            ('partner_id', '=', self.partner_id.id),
            ('company_id', '=', self.company_id.id),
            ('ref', '=', ref),
        ], limit=1)

        if existing_move:
            raise UserError(_(
                'Ya existe una factura de proveedor para la referencia '
                '%s: %s'
            ) % (
                ref,
                existing_move.display_name
            ))

        # ==========================================================
        # CUENTAS, DIARIO E IMPUESTOS
        # ==========================================================

        journal_id = self._get_journal_by_name('LIQ DESCUENTO CH')
        account_intereses = self._get_account_by_name('Intereses por descuento de CHPD')
        account_banco = self._get_account_by_name('Banco Macro CC $')
        account_impuestos = False
        if sellos > 0:
            account_impuestos = self._get_account_by_name('Impuestos Varios')

        tax_iva_105 = self._get_tax_by_name('IVA 10.5%')
        tax_perc_iibb_caba = False
        tax_perc_iva = False
        if percepcion_iibb_pdf > 0:
            tax_perc_iibb_caba = self._get_tax_by_name('Percepción IIBB CABA Sufrida')

        if iva_percepcion_pdf > 0:
            tax_perc_iva = self._get_tax_by_name('Percepción IVA Sufrida')

        # Solo se agregan los impuestos realmente presentes.
        interest_tax_ids = [tax_iva_105.id]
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
        attachment.copy({
            'res_model': 'account.move',
            'res_id': move.id,
        })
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
            tasa = max([self._parse_amount_ar(v) for v in tna_values])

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

        iva_raw = self._regex_value(text, [
            r'IVA\s+PESOS\s+10,50%\s*\$\s*([\d\.\,]+)',
        ])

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
        # Estos los leo para control/log. El IVA 10.5% lo calcula Odoo.
        iva_pdf = self._parse_amount_ar(iva_raw)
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
        existing_move = self.env['account.move'].search([
            ('move_type', '=', 'in_invoice'),
            ('partner_id', '=', self.partner_id.id),
            ('company_id', '=', self.company_id.id),
            ('ref', '=', ref),
        ], limit=1)

        if existing_move:
            raise UserError(_(
                'Ya existe una factura de proveedor para la referencia %s: %s'
            ) % (ref, existing_move.display_name))

        account_intereses = self._get_account_by_name('Intereses por descuento de CHPD')
        account_impuestos = self._get_account_by_name('Impuestos Varios')
        account_banco = self._get_account_by_name('Banco Nacion Argentina CC $')
        tax_iva_105 = self._get_tax_by_name('IVA 10.5%')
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
                    tax_iva_105.id,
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
        attachment.copy({
            'res_model': 'account.move',
            'res_id': move.id,
        })
        self.validation_payment_settlement(move)
        return move

    def _parse_provincia_descuento(self, attachment):
        self.ensure_one()
        _logger.info('Importando liquidación PROVINCIA DESCUENTO')
        return True

    def _parse_itau_descuento(self, attachment):
        self.ensure_one()
        _logger.info('Importando liquidación ITAU DESCUENTO')
        return True

    def _parse_santander_descuento(self, attachment):
        self.ensure_one()
        _logger.info('Importando liquidación SANTANDER DESCUENTO')
        return True

    def _parse_supervielle_descuento(self, attachment):
        self.ensure_one()
        _logger.info('Importando liquidación SUPERVIELLE DESCUENTO')
        return True
    
    def validation_payment_settlement(self, move):
        #VERIFICAR EL MONTO TOTAL EN UN PAGO DE PROVEEDOR PARTNER_ID Y X_AMOUNTS_TOTAL
        payment_group = self.env['account.payment.group'].search([
            ('partner_id', '=', self.partner_id.id),
            ('company_id', '=', self.company_id.id),
            ('x_payments_amount', '=', move.amount_total),
        ])
        if not payment_group:
            move.write({'is_payment_settlement': False})

    #---------------------------------------------------------
    # BIND DESCUENTO
    #---------------------------------------------------------
    def _parse_bind_descuento_standard(self, attachment):
        def _get_pdf_bytes(att):
            """
            Soporta:
            - ir.attachment con datas
            - binario base64 directo
            """
            data = att.datas if hasattr(att, 'datas') else att

            if isinstance(data, str):
                data = data.encode()

            return base64.b64decode(data)

        def _pdf_to_text(pdf_bytes):
            reader = PdfReader(BytesIO(pdf_bytes))
            text = ''
            for page in reader.pages:
                text += '\n' + (page.extract_text() or '')
            return text

        def _clean_text(value):
            value = value or ''
            value = unicodedata.normalize('NFKD', value)
            value = ''.join(c for c in value if not unicodedata.combining(c))
            value = value.upper()
            value = re.sub(r'\s+', ' ', value)
            return value.strip()

        def _parse_amount(value):
            """
            Soporta:
            86.139.897,94
            10891578.30
            2.000.000
            """
            if not value:
                return 0.0

            value = str(value)
            value = value.replace('$', '')
            value = value.replace('ARS', '')
            value = value.replace(' ', '').strip()

            if ',' in value and '.' in value:
                # Formato argentino: 86.139.897,94
                value = value.replace('.', '').replace(',', '.')
            elif ',' in value:
                value = value.replace(',', '.')
            elif value.count('.') > 1:
                # Formato 2.000.000
                value = value.replace('.', '')

            return float(value)

        def _parse_date(value):
            return datetime.strptime(value, '%d/%m/%Y').date()

        def _amount_required(text, pattern, label):
            m = re.search(pattern, text, re.I)
            if not m:
                raise UserError('No se pudo leer el importe de: %s' % label)
            return _parse_amount(m.group(1))

        def _find_account(code=None, name=None, required=True):
            domain = [
                ('company_id', '=', self.company_id.id),
                ('deprecated', '=', False),
            ]

            if code:
                account = self.env['account.account'].search(domain + [('code', '=', code)], limit=1)
                if account:
                    return account

            if name:
                account = self.env['account.account'].search(domain + [('name', 'ilike', name)], limit=1)
                if account:
                    return account

            if required:
                raise UserError(
                    'No se encontró la cuenta contable: %s %s' %
                    (code or '', name or '')
                )

            return self.env['account.account']

        def _find_tax(name, required=False):
            tax = self.env['account.tax'].search([
                ('company_id', '=', self.company_id.id),
                ('type_tax_use', '=', 'purchase'),
                ('name', 'ilike', name),
                ('active', '=', True),
            ], limit=1)

            if required and not tax:
                raise UserError('No se encontró el impuesto de compra: %s' % name)

            return tax

        pdf_bytes = _get_pdf_bytes(attachment)
        raw_text = _pdf_to_text(pdf_bytes)
        text = _clean_text(raw_text)

        # ---------------------------------------------------------
        # CABECERA
        # ---------------------------------------------------------
        liquidation_match = re.search(r'LIQUIDACION\s+(\d+)', text)
        if not liquidation_match:
            raise UserError('No se pudo detectar el número de liquidación BIND.')

        liquidation_number = liquidation_match.group(1)
        ref = 'DTO-%s' % liquidation_number

        header_match = re.search(
            r'(\d{2}/\d{2}/\d{4})\s+\$?\s*([\d\.,]+)\s+([\d\.,]+)%\s+\$?\s*([\d\.,]+)\s+(\d+)',
            text
        )

        if not header_match:
            raise UserError('No se pudo leer la cabecera de la liquidación BIND.')

        invoice_date = _parse_date(header_match.group(1))
        amount_acreditation = _parse_amount(header_match.group(2))
        tna = header_match.group(3)
        amount_checks = _parse_amount(header_match.group(4))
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

        iva_commission_amount = _amount_required(
            text,
            r'IVA SOBRE COMISIONES.*?ARS\s+[\d\.,]+%\s+\$?\s*([\d\.,]+)',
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

        iva_interest_amount = _amount_required(
            text,
            r'IVA SOBRE INTERESES\s+ARS\s+[\d\.,]+%\s+\$?\s*([\d\.,]+)',
            'IVA sobre intereses'
        )

        # ---------------------------------------------------------
        # VALIDAR DUPLICADO
        # ---------------------------------------------------------
        existing_move = self.env['account.move'].search([
            ('move_type', '=', 'in_invoice'),
            ('partner_id', '=', self.partner_id.id),
            ('company_id', '=', self.company_id.id),
            ('ref', '=', ref),
        ], limit=1)

        if existing_move:
            raise UserError(
                'Ya existe una factura de proveedor con referencia %s: %s' %
                (ref, existing_move.name)
            )

        # ---------------------------------------------------------
        # CUENTAS
        # Ajustá códigos si en tu base tienen otro código.
        # ---------------------------------------------------------
        account_interest = _find_account(
            code='5.6.1.01.040',
            name='Intereses por descuento de CHPD'
        )

        account_stamp = _find_account(
            code='5.4.1.01.010',
            name='Impuestos Varios'
        )

        account_ley_25413 = _find_account(
            code='1.1.4.05.050',
            name='Impuesto Ley 25413'
        )

        account_bind_bank = _find_account(
            code='1.1.1.02.001',
            name='Banco Industrial'
        )

        # ---------------------------------------------------------
        # IMPUESTOS
        # Ajustá los nombres si tus impuestos se llaman distinto.
        # ---------------------------------------------------------
        tax_iva_105 = _find_tax('IVA 10.5', required=True)
        tax_iva_21 = _find_tax('IVA 21', required=True)
        tax_iibb = _find_tax('Percepción IIBB CABA Sufrida', required=False)

        # ---------------------------------------------------------
        # LINEAS
        # ---------------------------------------------------------
        invoice_line_ids = []

        # Intereses
        interest_taxes = tax_iva_105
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
            'tax_ids': [(6, 0, tax_iva_21.ids)],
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

        move_vals = {
            'move_type': 'in_invoice',
            'partner_id': self.partner_id.id,
            'company_id': self.company_id.id,
            'invoice_date': invoice_date,
            'date': invoice_date,
            'invoice_date_due': invoice_date,
            'ref': ref,
            'invoice_line_ids': invoice_line_ids,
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
        attachment.copy({
            'res_model': 'account.move',
            'res_id': move.id,
        })
        self.validation_payment_settlement(move)
        return move
    
    def _prepare_move_vals_bind_mav(self, data, journal_id):
        invoice_lines = []
        def _find_account(code=None, name=None, required=True):
            domain = [('company_id', '=', self.company_id.id), ('deprecated', '=', False)]
            if code:
                account = self.env['account.account'].search(domain + [('code', '=', code)], limit=1)
                if account:
                    return account

            if name:
                account = self.env['account.account'].search(domain + [('name', 'ilike', name)], limit=1)
                if account:
                    return account

            if required:
                raise UserError(
                    'No se encontró la cuenta contable: %s %s' %
                    (code or '', name or '')
                )

            return self.env['account.account']

        account_bind_bank = _find_account(
            code='1.1.1.02.001',
            name='Banco Industrial'
        )
        account_intereses = _find_account(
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
            'ref': 'BIND MAV',
            'invoice_line_ids': invoice_lines,
            'tna_porcent': data['tna'],
            'journal_id': journal_id.id,
        }
        return move_vals
        
    def _validate_account_payment_group_attach_mav(self, attachments):
        """
        Lee cada boleto BIND MAV.

        - Suma el Importe Neto de todos los PDF.
        - Calcula intereses como Valor Nominal - Importe Neto.
        - Compara el total neto contra las órdenes de pago.
        """
        self.ensure_one()

        if not attachments:
            raise UserError(_('No se encontraron archivos PDF para validar.'))

        if not self.account_payment_group_ids:
            raise UserError(_('Debe seleccionar al menos una Orden de Pago.'))

        currency = self.company_id.currency_id
        total_importe_neto = 0.0
        total_intereses = 0.0
        pdf_details = []
        common_invoice_date = False
        common_tna = False
        for attachment in attachments.sorted(key=lambda att: att.name or ''):
            text = self._extract_pdf_text(attachment)
            common_data = self._extract_bind_mav_common_data(attachment, text)
            invoice_date = common_data['invoice_date']
            tna = common_data['tna']
            # -----------------------------------------------------
            # VALIDAR FECHA DE LIQUIDACIÓN
            # -----------------------------------------------------
            if not common_invoice_date:
                common_invoice_date = invoice_date
            elif invoice_date != common_invoice_date:
                raise UserError(_(
                    'Los PDF no tienen la misma Fecha de Liquidación.'
                    '\n\n'
                    'Fecha esperada: %s\n'
                    'Archivo diferente: %s\n'
                    'Fecha encontrada: %s'
                ) % (
                    common_invoice_date.strftime('%d/%m/%Y'),
                    attachment.name,
                    invoice_date.strftime('%d/%m/%Y'),
                ))

            # -----------------------------------------------------
            # VALIDAR TNA
            # -----------------------------------------------------
            if not common_tna:
                common_tna = tna
            elif float_compare(tna, common_tna, precision_digits=4) != 0:
                raise UserError(_(
                    'Los PDF no tienen la misma T.N.A.'
                    '\n\n'
                    'T.N.A. esperada: %.4f%%\n'
                    'Archivo diferente: %s\n'
                    'T.N.A. encontrada: %.4f%%'
                ) % (common_tna, attachment.name, tna))

            _logger.info(
                'BIND MAV - PDF: %s - '
                'Fecha liquidación: %s - '
                'TNA: %.4f%%',
                attachment.name,
                invoice_date.strftime('%d/%m/%Y'),
                tna,
            )            
            # -----------------------------------------------------
            # VALOR NOMINAL
            #
            # Ejemplo:
            # V/N: 1.444.075,00
            # -----------------------------------------------------
            valor_nominal_raw = self._regex_value(text, [
                r'V\s*/\s*N\s*:?\s*\$?\s*([\d\.,]+)',
                # Respaldo usando la fila anterior a D. Mercado.
                r'([\d\.,]+)\s+[\d\.,]+\s+'
                r'ARANCEL\s+[\d\.,]+\s*%\s*P\.?\s*A\.?',
            ])

            if not valor_nominal_raw:
                raise UserError(_(
                    'No se pudo detectar el Valor Nominal/V.N. '
                    'en el archivo "%s".'
                ) % attachment.name)

            valor_nominal = self._parse_amount_mixed(
                valor_nominal_raw
            )

            # -----------------------------------------------------
            # IMPORTE NETO
            #
            # Ejemplo:
            # Importe Neto 1,397,455.31
            # -----------------------------------------------------
            importe_neto_raw = self._regex_value(text, [
                r'IMPORTE\s+NETO\s*:?\s*'
                r'(?:ARS\s*)?\$?\s*([\d\.,]+)',
            ])

            if not importe_neto_raw:
                raise UserError(_(
                    'No se pudo detectar el Importe Neto '
                    'en el archivo "%s".'
                ) % attachment.name)

            importe_neto = self._parse_amount_mixed(
                importe_neto_raw
            )

            # -----------------------------------------------------
            # INTERESES TOTALES / DESCUENTO TOTAL
            #
            # Valor nominal menos importe neto.
            # Incluye:
            # - Interés financiero
            # - Derecho de Mercado
            # - Arancel
            # - Gastos
            # - IVA
            # - Otros descuentos
            # -----------------------------------------------------
            intereses = currency.round(
                valor_nominal - importe_neto
            )

            if intereses < 0:
                raise UserError(_(
                    'El Importe Neto es superior al Valor Nominal '
                    'en el archivo "%s".\n\n'
                    'Valor Nominal: %.2f\n'
                    'Importe Neto: %.2f'
                ) % (
                    attachment.name,
                    valor_nominal,
                    importe_neto,
                ))

            total_importe_neto += importe_neto
            total_intereses += intereses

            pdf_details.append({
                'attachment': attachment,
                'name': attachment.name,
                'valor_nominal': valor_nominal,
                'importe_neto': importe_neto,
                'intereses': intereses,
            })

            _logger.info(
                'BIND MAV - PDF: %s - '
                'Valor nominal: %.2f - '
                'Importe neto: %.2f - '
                'Intereses totales: %.2f',
                attachment.name,
                valor_nominal,
                importe_neto,
                intereses,
            )

        total_importe_neto = currency.round(total_importe_neto)
        total_intereses = currency.round(total_intereses)
        total_neto = total_importe_neto + total_intereses
        # ---------------------------------------------------------
        # TOTAL DE LAS ÓRDENES DE PAGO
        # ---------------------------------------------------------
        total_payment_groups = currency.round(sum(self.account_payment_group_ids.mapped('x_payments_amount')))
        # ---------------------------------------------------------
        # COMPARAR IMPORTE NETO CONTRA ÓRDENES DE PAGO
        # ---------------------------------------------------------
        if currency.compare_amounts(total_neto, total_payment_groups) != 0:
            difference = currency.round(total_neto - total_payment_groups)
            pdf_lines = '\n'.join(
                '- %s: nominal %.2f | neto %.2f | intereses %.2f' % (
                    detail['name'],
                    detail['valor_nominal'],
                    detail['importe_neto'],
                    detail['intereses'],
                )
                for detail in pdf_details
            )

            raise UserError(_(
                'El total neto de los PDF no coincide con el total '
                'de las Órdenes de Pago.\n\n'
                'Detalle de los PDF:\n%s\n\n'
                'Total Neto PDF: %.2f\n'
                'Total Órdenes de Pago: %.2f\n'
                'Diferencia: %.2f\n\n'
                'Total intereses/descuentos: %.2f'
            ) % (
                pdf_lines,
                total_neto,
                total_payment_groups,
                difference,
                total_intereses,
            ))

        _logger.info(
            'BIND MAV validado correctamente - '
            'Total neto: %.2f - '
            'Total O.P.: %.2f - '
            'Total intereses: %.2f',
            total_neto,
            total_payment_groups,
            total_intereses,
        )

        return {
            'attachments': attachments,
            'tna': common_tna,
            'invoice_date': common_invoice_date,
            'total_importe_neto': total_importe_neto,
            'total_intereses': total_intereses,
            'total_neto': total_neto,
        }
    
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

                        # gap 0: número duplicado.
                        # gap <= límite: misma secuencia.
                        if 0 <= gap <= max_sequence_gap:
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
        }
        
    def _extract_bind_mav_pdf_data(self, attachment):
        self.ensure_one()

        currency = self.company_id.currency_id
        text = self._extract_pdf_text(attachment)

        common_data = self._extract_bind_mav_common_data(
            attachment,
            text,
        )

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

        journal = self._get_journal_by_name(
            'LIQ DESCUENTO CH'
        )

        created_moves = self.env['account.move']

        for data in sequence_data_list:
            payment_group = data['payment_group']

            data['ref'] = (
                'BIND MAV DD%06d-DD%06d'
                % (
                    data['start_dd'],
                    data['end_dd'],
                )
            )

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

        # ---------------------------------------------------------
        # BIND MAV: procesar todos los ZIP una sola vez
        # ---------------------------------------------------------
        if code == 'bind_descuento' and self.is_mav:
            moves, mav_notifications = (
                self._parse_bind_descuento_mav()
            )

            created_moves |= moves
            notifications.extend(mav_notifications)

        else:
            parser_method_name = config.get('parser')
            parser_method = getattr(
                self,
                parser_method_name,
                False,
            )

            if not parser_method:
                raise UserError(_(
                    'No existe el método parser "%s".'
                ) % parser_method_name)

            for attachment in self.attachment_ids:
                move = parser_method(attachment)

                if move:
                    created_moves |= move

        move_action = {
            'type': 'ir.actions.act_window',
            'name': _('Facturas creadas'),
            'res_model': 'account.move',
            'view_mode': 'tree,form',
            'domain': [('id', 'in', created_moves.ids)],
        }

        # No bloquea. Muestra una advertencia y luego abre facturas.
        if notifications:
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': _(
                        'Importación completada con observaciones'
                    ),
                    'message': '\n'.join(notifications),
                    'type': 'warning',
                    'sticky': True,
                    'next': move_action,
                },
            }

        return move_action