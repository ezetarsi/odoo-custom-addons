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
    _description = "Wizard Ajuste de stock ERP"

    stock_erp_id = fields.Many2one("stock.erp", string="Producto", required=True)
    date = fields.Date(string="Fecha de actualización", default=fields.Date.context_today, required=True)
    qty_fisica = fields.Integer(string="Cantidad Física", required=True)
    qty_fisica_updated = fields.Integer(string="Cantidad a Ajustar", default=0, required=True)
    type_update = fields.Selection([('increase', 'Incrementar'), ('decrease', 'Disminuir')], 
                                   default='increase', string="Tipo", required=True)



    @api.onchange('qty_fisica_updated', 'type_update')
    def _onchange_qty_fisica_updated(self):
        if self.qty_fisica_updated < 0:
            raise ValidationError(_("La cantidad a ajustar no puede ser negativa."))

    def action_confirm(self):
        self.ensure_one()
        if self.qty_fisica_updated == 0:
            raise ValidationError(_("La cantidad a ajustar no puede ser cero."))
        
        if self.qty_fisica < 0:
            raise ValidationError(_("La cantidad física no puede ser negativa."))
        
        if self.qty_fisica_updated < 0:
            raise ValidationError(_("La cantidad física actualizada no puede ser negativa."))
        
        qty_update = self.qty_fisica + self.qty_fisica_updated if self.type_update == 'increase' else self.qty_fisica - self.qty_fisica_updated
        if qty_update < 0:
            raise ValidationError(_("La cantidad física actualizada no puede ser negativa."))
        
        type_update_str = "incrementó" if self.type_update == 'increase' else "disminuyó"
        #crear una linea de product.moves con la cantidad actualizada
        self.env['product.moves'].create({
            'stock_erp_id': self.stock_erp_id.id,
            'product_id': self.stock_erp_id.product_id.id,
            'date': self.date,
            'type': 'adjustment',
            'reason': 'adjustment',
            'origin': f'Se {type_update_str} la cantidad física.',
            'quantity': self.qty_fisica_updated,
        })
        
        stock_erp = self.env['stock.erp'].browse(self.stock_erp_id.id)
        stock_erp.write({
            'fisico_unidades': qty_update,
        })
        
        message = _("Se ha actualizado la cantidad física del stock ERP a: %s unidades.") % (qty_update)
        stock_erp.message_post(body=message)
        
        return {
            'type': 'ir.actions.client',
            'tag': 'reload',
        }
                