from odoo import models, fields, api


class PurchaseInherit(models.Model):
    _inherit = 'purchase.order'
    
    china_purchase = fields.Boolean('Compra china', default=False)

class PurchaseLineInherit(models.Model):
    _inherit = 'purchase.order.line'

    observaciones = fields.Text(string="Observaciones")
    
    @api.onchange('product_id')
    def _onchange_product_id(self):
        for record in self:
            if record.product_id:
                record.product_uom = 1
                
                
    #QUE ME DEJE ELIMINAR LINEA DE COMPRA YA CONFIRMADA
    def unlink(self):
        orders = self.mapped('order_id')
        res = models.Model.unlink(self)
        #recalcular el importe de las ordenes afectadas
        orders.exists()._amount_all()
        return res