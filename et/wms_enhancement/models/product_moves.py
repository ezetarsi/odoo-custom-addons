from odoo import models, fields, api, _
from odoo.exceptions import AccessError, UserError, ValidationError


class ProductMoves(models.Model):
    _name = 'product.moves'

    stock_erp_id = fields.Many2one(comodel_name="stock.erp", string="Stock ERP")
    partner_id = fields.Many2one(comodel_name="res.partner", string="Cliente")
    product_id = fields.Many2one(comodel_name="product.product", string="Producto")
    date = fields.Datetime(string="Fecha", default=fields.Datetime.now)
    type = fields.Selection([
        ('income', 'Ingreso'),
        ('internal', 'Interno'),
        ('delivery', 'Entrega'),
        ('adjustment', 'Ajuste')
    ], string="Tipo")
    reason = fields.Selection([
        ('purchase', 'Compra'),
        ('return', 'Devolución'),
        ('disassembly', 'Desarmado'),
        ('sale', 'Venta'),
        ('adjustment', 'Ajuste')
    ], string="Motivo")
    origin = fields.Char(string="Documento")
    china_purchase_id = fields.Char(string="Compra China")
    return_id = fields.Many2one(comodel_name="return.move", string="Devolución")
    sale_id = fields.Many2one(comodel_name="sale.order", string="Pedido de Venta")
    task_id = fields.Many2one(comodel_name="wms.task", string="Tarea Asociada")
    quantity = fields.Float(string="Cantidad")  