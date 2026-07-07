# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError
import re
import unicodedata
import logging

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
            raise UserError(_('No existe el método "%s" en el wizard.') % parser_method_name)

        for attachment in self.attachment_ids:
            parser_method(attachment)

        return {
            'type': 'ir.actions.client',
            'tag': 'reload',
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
        _logger.info('Importando liquidación CREDICOOP DESCUENTO')
        return True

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