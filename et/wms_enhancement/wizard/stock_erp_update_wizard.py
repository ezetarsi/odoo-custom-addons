from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
import base64, math, re, unicodedata
from io import BytesIO
from datetime import datetime, date
from openpyxl import load_workbook
import logging

_logger = logging.getLogger(__name__)

class StockErpUpdateWizard(models.TransientModel):
    _name = "stock.erp.update.wizard"
    _description = "Wizard para actualizar stock ERP"

    stock_erp_id = fields.Many2one("stock.erp", string="Tarea de Transferencia a actualizar", required=True)
    date = fields.Date(string="Fecha de actualización", default=fields.Date.context_today, required=True)
    qty_fisica = fields.Integer(string="Cantidad Física", required=True)
    qty_fisica_updated = fields.Integer(string="Cantidad Física Actualizada", default=0, required=True)


    def action_confirm(self):
        self.ensure_one()
        if self.qty_fisica < 0:
            raise ValidationError(_("La cantidad física no puede ser negativa."))
        
        if self.qty_fisica_updated < 0:
            raise ValidationError(_("La cantidad física actualizada no puede ser negativa."))
        
        #crear una linea de product.moves con la cantidad actualizada
        self.env['product.moves'].create({
            'stock_erp_id': self.stock_erp_id.id,
            'product_id': self.stock_erp_id.product_id.id,
            'date': self.date,
            'type': 'adjustment',
            'reason': 'adjustment',
            'origin': f'Actualización de stock ERP {self.stock_erp_id.name}',
            'quantity': self.qty_fisica_updated - self.stock_erp_id.fisico_unidades, #ejemplo:
        })
        
        stock_erp = self.env['stock.erp'].browse(self.stock_erp_id.id)
        stock_erp.write({
            'fisico_unidades': self.qty_fisica_updated,
        })
        
        message = _("Se ha actualizado la cantidad física del stock ERP [%s] a %s unidades.") % (self.stock_erp_id.product_id.default_code, self.qty_fisica_updated)
        stock_erp.message_post(body=message)
        
        return {
            'type': 'ir.actions.client',
            'tag': 'reload',
        }
                