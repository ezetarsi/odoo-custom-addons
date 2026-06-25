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
                
    @api.ondelete(at_uninstall=False)
    def _unlink_except_purchase_or_done(self):
        """
        Anula la restricción estándar que impide borrar líneas
        de compra en estado purchase/done.
        """
        return


    #QUE ME DEJE ELIMINAR LINEA DE COMPRA YA CONFIRMADA
    def unlink(self):
        orders = self.mapped('order_id')
        res = super(PurchaseLineInherit, self).unlink()
        orders
        return res