from odoo import models, fields, api, _
from odoo.http import request, content_disposition
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from io import BytesIO
from datetime import datetime
from odoo.exceptions import UserError, AccessError
import logging
import math
import requests
from itertools import groupby
from datetime import timedelta

class StockMovesERP(models.Model):
    _name = 'stock.moves.erp'
    
    name = fields.Char()
    stock_erp = fields.Many2one('stock.erp')
    sale_id = fields.Many2one('sale.order')
    sale_line_id = fields.Many2one('sale.order.line', ondelete='set null')
    partner_id = fields.Many2one('res.partner')
    product_id = fields.Many2one('product.product')
    quantity = fields.Integer("Comprometido Inicial")
    quantity_compromising = fields.Integer(string="Comprometido Actual")
    quantity_prepared = fields.Integer("Preparado", help="Lo que está enviado a Digip")
    quantity_delivered = fields.Integer("Entregado", help="Lo que ya está remitido")
    bultos = fields.Float(compute="_compute_bultos")
    uxb = fields.Integer()
    type = fields.Selection(selection=[('reserve', 'Reserva'), ('delivery', 'Entrega'), ('preparation', 'Preparación')])
    is_compromised = fields.Boolean(string="Comprometido", default=False)
    digip = fields.Selection(string="Digip", selection=[
        ('sent', 'Enviado'),
        ('no', 'No Enviado'),
    ], default="no")
    state = fields.Selection(selection=[
        ('active', 'Activo'),
        ('cancel', 'cancelado'),
    ], string="Estado", default='active')

    @api.model
    def create(self, vals):
        records = super().create(vals)
        for record in records:
            if record.quantity_compromising <= record.stock_erp.disponible_unidades:
                record.update_compromised(record.quantity_compromising)
        return records


    def update_compromised(self, quantity):
        for record in self:
            record.stock_erp.comprometido_unidades += quantity
            record.is_compromised = True
            record.sale_line_id.is_compromised = True
            record.sale_line_id.is_available = True

    def unreserve_stock_from_sale(self):
        for record in self:
            if record.is_compromised:
                record.stock_erp.comprometido_unidades -= record.quantity_compromising
            record.unlink()
    
    def compromised_stock(self):
        for record in self:
            if not record.is_compromised:
                if record.quantity_compromising <= record.stock_erp.disponible_unidades:
                    record.update_compromised(record.quantity_compromising)
                    #message_post 
                    record.stock_erp.message_post(body=_("Se ha comprometido el stock del pedido: %s, en la cantidad de %s unidades.") % (record.origin, record.quantity_compromising))
                else:
                    raise UserError(_("No hay suficiente stock disponible para comprometer esta cantidad. Disponible: %s, Intentado comprometer: %s") % (record.stock_erp.disponible_unidades, record.quantity_compromising))

    def unreserve_stock(self):
        for record in self:
            if record.is_compromised:
                record.stock_erp.comprometido_unidades -= record.quantity_compromising
                record.is_compromised = False
                record.sale_line_id.is_compromised = False
                #message_post 
                record.stock_erp.message_post(body=_("Se ha liberado el stock comprometido del pedido: %s, en la cantidad de %s unidades.") % (record.origin, record.quantity))

    @api.depends('quantity')
    def _compute_bultos(self):
        for record in self:
            if record.uxb:
                record.bultos = record.quantity / record.uxb
            else:
                record.bultos = 0

    
                
    def eliminar_duplicados(self):
        records = self.exists().sorted('id')
        to_delete = self.env['stock.moves.erp']
        seen_keys = set()
        delete = 0
        for record in records:
            key = (record.sale_line_id.id, record.product_id.id)

            if key in seen_keys:
                to_delete |= record
            else:
                seen_keys.add(key)

        if to_delete:
            to_delete.unlink()
            delete += len(to_delete)
            

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Duplicados eliminados',
                'message': f"Se eliminaron {delete} registros duplicados correctamente.",
                'type': 'success',
                'sticky': True,
            }
        }
        
