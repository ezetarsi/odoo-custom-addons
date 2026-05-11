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
    origin = fields.Char(string="Pedido", compute="_compute_origin")
    sale_id = fields.Many2one('sale.order')
    preselection_id = fields.Many2one('wms.preselection')
    sale_line_id = fields.Many2one('sale.order.line', ondelete='set null')
    partner_id = fields.Many2one('res.partner')
    # task_id = fields.One2many('wms.task', inverse_name='stock_move_erp', string="Tarea")
    product_id = fields.Many2one('product.product')
    quantity = fields.Integer("Comprometido")
    quantity_prepared = fields.Integer("Preparado", help="Lo que está enviado a Digip")
    quantity_delivered = fields.Integer("Entregado", help="Lo que ya está remitido")
    bultos = fields.Float(compute="_compute_bultos")
    uxb = fields.Integer()
    type = fields.Selection(selection=[('reserve', 'Reserva'), ('delivery', 'Entrega'), ('preparation', 'Preparación')])
    is_compromised = fields.Boolean(string="Comprometido", default=False)
    
    @api.model
    def create(self, vals):
        
        records = super().create(vals)

        for record in records:
            if record.quantity <= record.stock_erp.disponible_unidades:
                record.update_compromised(record.quantity)
        return records


    def update_compromised(self, quantity):
        for record in self:
            record.stock_erp.increase_comprometido_unidades(quantity)
            record.is_compromised = True
            record.sale_line_id.is_compromised = True
            record.sale_line_id.is_available = True

    def unreserve_stock_from_sale(self):
        for record in self:
            if record.is_compromised:
                record.stock_erp.comprometido_unidades -= record.quantity
            record.unlink()
    
    def compromised_stock(self):
        for record in self:
            if not record.is_compromised:
                if record.quantity <= record.stock_erp.disponible_unidades:
                    record.update_compromised(record.quantity)
                    record.stock_erp.update_sale_line_ids()
                else:
                    raise UserError(_("No hay suficiente stock disponible para comprometer esta cantidad. Disponible: %s, Intentado comprometer: %s") % (record.stock_erp.disponible_unidades, record.quantity))

    def unreserve_stock(self):
        for record in self:
            if record.is_compromised:
                record.stock_erp.comprometido_unidades -= record.quantity
                record.is_compromised = False
                record.sale_line_id.is_compromised = False
                record.stock_erp.update_sale_line_ids()


    @api.depends('quantity')
    def _compute_bultos(self):
        for record in self:
            if record.uxb:
                record.bultos = record.quantity / record.uxb
            else:
                record.bultos = 0

    @api.depends('sale_id', 'preselection_id')
    def _compute_origin(self):
        for record in self:
            if record.sale_id:
                record.origin = record.sale_id.name
            elif record.preselection_id:
                record.origin = record.preselection_id.name
            else:
                record.origin = 'Sin origen'
                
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