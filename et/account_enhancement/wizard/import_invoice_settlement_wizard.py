# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
import base64
import re
import unicodedata
from io import BytesIO
from datetime import datetime, date
from openpyxl import load_workbook
import logging
_logger = logging.getLogger(__name__)


class ImportInvoiceSettlementWizard(models.TransientModel):
    _name = 'import.invoice.settlement.wizard'
    _description = 'Wizard: Importar Liquidación de Cheques'

    partner_id = fields.Many2one('res.partner', 'Proveedor', domain=[('supplier_rank', '>', 0)], required=True)
    company_id = fields.Many2one('res.company', 'Compañía a Facturar', required=True,
                              default=lambda self: self.env.company)
    #subir varios archivos pdf
    file = fields.Binary('Archivos PDF', required=True)

    def action_import_invoice_settlement(self):
        if not self.file:
            raise UserError(_('Por favor, seleccione un archivo PDF para importar.'))


        
        return {
            'type': 'ir.actions.client',
            'tag': 'reload',
        }