# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError
import re, unicodedata, logging, base64
from io import BytesIO
from datetime import datetime
try:
    from pypdf import PdfReader
except Exception:
    PdfReader = None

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
    _description = 'Wizard: Importar Liquidación de Cheques'

    partner_id = fields.Many2one('res.partner', string='Proveedor', required=True)
    company_id = fields.Many2one('res.company', string='Compañía a Facturar', required=True,default=lambda self: self.env.company)
    attachment_ids = fields.Many2many(
        comodel_name='ir.attachment',
        relation='import_invoice_settlement_ir_attachment_rel',
        column1='wizard_id',
        column2='attachment_id',
        string='Archivos PDF',
        required=True
    )
    liquidation_provider_code = fields.Selection(selection=LIQUIDATION_PROVIDER_SELECTION, string='Tipo de liquidación', readonly=True)
    liquidation_provider_found = fields.Boolean(string='Proveedor reconocido', readonly=True)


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
    def _extract_pdf_text(self, attachment):
        if not PdfReader:
            raise UserError(_('Falta instalar pypdf. Ejecutá: pip install pypdf'))

        if not attachment.datas:
            raise UserError(_('El archivo %s está vacío.') % attachment.name)

        try:
            pdf_data = base64.b64decode(attachment.datas)
            reader = PdfReader(BytesIO(pdf_data))

            text = ''
            for page in reader.pages:
                text += page.extract_text() or ''
                text += '\n'

            return text

        except Exception as e:
            raise UserError(_('No se pudo leer el PDF %s: %s') % (attachment.name, e))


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

        value = value.strip()

        try:
            return datetime.strptime(value, '%d/%m/%Y').date()
        except Exception:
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



    def action_import_invoice_settlement(self):
        self.ensure_one()
        if not self.attachment_ids:
            raise UserError(_('Por favor, seleccione al menos un archivo PDF para importar.'))

        code, config = self._get_liquidation_provider_config(self.partner_id)
        if not code:
            raise UserError(_(
                'El proveedor "%s" no está configurado para importar liquidaciones PDF.'
            ) % self.partner_id.display_name)

        parser_method_name = config.get('parser')
        parser_method = getattr(self, parser_method_name, False)
        if not parser_method:
            raise UserError(_('No existe el método parser "%s".') % parser_method_name)

        created_moves = self.env['account.move']
        for attachment in self.attachment_ids:
            move = parser_method(attachment)
            if move:
                created_moves |= move

        return {
            'type': 'ir.actions.act_window',
            'name': 'Facturas creadas',
            'res_model': 'account.move',
            'view_mode': 'tree,form',
            'domain': [('id', 'in', created_moves.ids)],
        }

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
        _logger.info('Importando liquidación BIND DESCUENTO')
        return True

    def _parse_credicoop_descuento(self, attachment):
        self.ensure_one()

        text = self._extract_pdf_text(attachment)
        invoice_date_raw = self._regex_value(text, [
            r'Datos de la Operaci[oó]n.*?(\d{2}/\d{2}/\d{4})\s*Fecha:',
            r'Liquidaci[oó]n de Cheques\s+(\d{2}/\d{2}/\d{4})',
            r'Fecha:\s*(\d{2}/\d{2}/\d{4})',
        ])

        operation_number = self._regex_value(text, [
            r'Nro\.?\s*de\s*Operaci[oó]n:\s*([0-9]+)',
            r'Fecha:\s*\n?\s*([0-9]{6,})',
            r'(\d{6,})\s*\nCO\s*-\s*Compra',
        ])

        tasa_raw = self._regex_value(text, [
            r'Tasa\s*\(TNA\):\s*([\d\.,]+)\s*%',
        ])

        sellos_raw = self._regex_value(text, [
            r'Impuesto de Sellos:\s*Capital\s*([\d\.,]+)\s*\$?',
        ])

        intereses_raw = self._regex_value(text, [
            r'Intereses:\s*([\d\.,]+)\s*\$?',
        ])

        iva_intereses_raw = self._regex_value(text, [
            r'IVA Intereses y Comisiones:\s*([\d\.,]+)\s*\$?',
        ])

        iva_percepcion_raw = self._regex_value(text, [
            r'IVA Percepci[oó]n RG 2408:\s*([\d\.,]+)\s*\$?',
        ])

        percepcion_agip_raw = self._regex_value(text, [
            r'Perc\.?Ing\.?Br\.?CABA:\s*([\d\.,]+)\s*\$?',
        ])

        neto_acreditar_raw = self._regex_value(text, [
            r'Neto a Acreditar:\s*([\d\.,]+)\s*\$?',
        ])

        invoice_date = self._parse_date_ar(invoice_date_raw)
        tasa = self._parse_amount_ar(tasa_raw)

        sellos = self._parse_amount_ar(sellos_raw)
        intereses = self._parse_amount_ar(intereses_raw)
        iva_intereses = self._parse_amount_ar(iva_intereses_raw)
        iva_percepcion = self._parse_amount_ar(iva_percepcion_raw)
        percepcion_agip = self._parse_amount_ar(percepcion_agip_raw)
        neto_acreditar = self._parse_amount_ar(neto_acreditar_raw)

        if not invoice_date:
            raise UserError(_('No se pudo detectar la Fecha de Factura en %s.') % attachment.name)

        if not operation_number:
            raise UserError(_('No se pudo detectar el Nro. de Operación en %s.') % attachment.name)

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

        account_impuestos = self._get_account_by_name('Impuestos Varios')
        account_banco = self._get_account_by_name(self.partner_id.name)

        tag_iva_percepcion = self._get_tag_by_name('IVA Percepción')
        tag_agip = self._get_tag_by_name('Percepciones AGIP')

        invoice_lines = []

        if neto_acreditar:
            invoice_lines.append(self._make_invoice_line(
                'Neto a Acreditar - %s' % ref,
                account_banco,
                neto_acreditar
            ))

        if sellos:
            invoice_lines.append(self._make_invoice_line(
                'Impuesto de Sellos: Capital - %s' % ref,
                account_impuestos,
                sellos
            ))

        if intereses:
            invoice_lines.append(self._make_invoice_line(
                'Intereses - %s' % ref,
                account_impuestos,
                intereses
            ))

        if iva_intereses:
            invoice_lines.append(self._make_invoice_line(
                'IVA Intereses y Comisiones - %s' % ref,
                account_impuestos,
                iva_intereses
            ))

        if iva_percepcion:
            invoice_lines.append(self._make_invoice_line(
                'IVA Percepción RG 2408 - %s' % ref,
                account_impuestos,
                iva_percepcion,
                tag=tag_iva_percepcion
            ))

        if percepcion_agip:
            invoice_lines.append(self._make_invoice_line(
                'Perc.Ing.Br.CABA - %s' % ref,
                account_impuestos,
                percepcion_agip,
                tag=tag_agip
            ))

        if not invoice_lines:
            raise UserError(_('No se detectaron importes para crear la factura en %s.') % attachment.name)

        move_vals = {
            'move_type': 'in_invoice',
            'partner_id': self.partner_id.id,
            'company_id': self.company_id.id,
            'invoice_date': invoice_date,
            'ref': ref,
            'liquidation_tna': tasa,
            'liquidation_operation_number': operation_number,
            'invoice_line_ids': invoice_lines,
        }

        move = self.env['account.move'].with_company(self.company_id).create(move_vals)

        attachment.copy({
            'res_model': 'account.move',
            'res_id': move.id,
        })

        return move

    def _parse_itau_descuento(self, attachment):
        self.ensure_one()
        _logger.info('Importando liquidación ITAU DESCUENTO')
        return True

    def _parse_macro_descuento(self, attachment):
        self.ensure_one()
        _logger.info('Importando liquidación MACRO DESCUENTO')
        return True

    def _parse_nacion_descuento(self, attachment):
        self.ensure_one()
        _logger.info('Importando liquidación NACION DESCUENTO')
        return True

    def _parse_provincia_descuento(self, attachment):
        self.ensure_one()
        _logger.info('Importando liquidación PROVINCIA DESCUENTO')
        return True

    def _parse_santander_descuento(self, attachment):
        self.ensure_one()
        _logger.info('Importando liquidación SANTANDER DESCUENTO')
        return True

    def _parse_supervielle_descuento(self, attachment):
        self.ensure_one()
        _logger.info('Importando liquidación SUPERVIELLE DESCUENTO')
        return True