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
_logger = logging.getLogger(__name__)

class SaleOrderInherit(models.Model):
    _inherit = 'sale.order'

    is_preselection_sale = fields.Boolean(string="Es un pedido de preselección?", compute="_compute_is_pre_sale", store=True)

    @api.depends('partner_id')
    def _compute_is_pre_sale(self):
        for record in self:
            if record.partner_id:
                if record.partner_id.category_id.filtered(lambda c: c.name == 'PRE'):
                    record.is_preselection_sale = True
                else:
                    record.is_preselection_sale = False
            else:
                record.is_preselection_sale = False

    # Para ver si se compromete o no en STOCK ERP
    @api.onchange('preselecion_id')
    def _onchange_preselection_id(self):
        return

    def update_available(self):
        for record in self:
            record.order_line.update_available()
    
        
    def unreserve_stock_sale_order(self):
        for record in self:
            if record.order_line:
                for line in record.order_line:
                    stock_move_erp = self.env['stock.moves.erp'].search([('sale_line_id', '=', line.id)], limit=1)

                    if stock_move_erp:
                        stock_move_erp.unreserve_stock()

    def unlink(self):
        for record in self:
            if record.order_line:
                for line in record.order_line:
                    stock_moves_erp_res = self.env['stock.moves.erp'].search([('sale_line_id', '=', line.id)], limit=1)
                    if stock_moves_erp_res:
                        stock_moves_erp_res.unreserve_stock_from_sale()
                        stock_moves_erp_res.unlink()
            return super().unlink()



class SaleOrderLineInherit(models.Model):
    _inherit = 'sale.order.line'    

    is_available = fields.Boolean(string='Disponible', store=True, defaulta=False)
    is_cancelled = fields.Boolean(default=False)
    is_compromised = fields.Boolean(default=False, tracking=True)
    disponible_unidades = fields.Integer(string="Disponible")

    
    def create(self, vals):        
        response = super().create(vals)
        for record in response:
            record.create_stock_move_erp()
            record.update_disponible_unidades()
            record.update_available()
        return response


    def write(self, vals):
        lines_to_update = self.env['sale.order.line']

        if 'product_uom_qty' in vals:
            new_demand = vals.get('product_uom_qty')

            for line in self:
                old_demand = line.product_uom_qty

                if new_demand != old_demand:
                    lines_to_update |= line

        res = super().write(vals)

        for line in lines_to_update:
            line.update_stock_erp()

        return res
    
    
    def unlink(self):
        for record in self:            
            if not record.order_id.is_preselection_sale:  
                stock_moves_erp_res = self.env['stock.moves.erp'].search([('sale_line_id', '=', record.id)], limit=1)
                if stock_moves_erp_res:
                    stock_moves_erp_res.unreserve_stock_from_sale()
                    stock_moves_erp_res.unlink()
            return super().unlink()


    def update_available(self):
        for record in self:            
            if not record.order_id.is_preselection_sale:  
                stock_erp = self.env['stock.erp'].search([('product_id', '=', record.product_id.id)])
                if stock_erp and record.product_uom_qty <= stock_erp.disponible_unidades:
                    record.is_available = True
            else:
                record.is_available = True
                record.is_compromised = True


    def create_stock_move_erp(self):
        for record in self:            

            if not record.order_id.is_preselection_sale:                
                vals = {}
                
                stock_erp = self.env['stock.erp'].search([
                    ('product_id', '=', record.product_id.id)
                ], limit=1)
                if not stock_erp:
                    raise UserError(f'No se encontró el producto en stock ERP para comprometer. Código: [{record.product_id.default_code}] {record.product_id.name}')

                #VERIFCAR SI YA EXISTE UNA LINEA YA CREADA Y RESERVADA PARA ESTA LÍNEA DE PEDIDO, SI EXISTE NO CREAR OTRA, SOLO RESEVAR DE ESA
                stock_move_erp = self.env['stock.moves.erp'].search([('sale_line_id', '=', record.id), ('type', '=', 'reserve')], limit=1)
                
                if stock_move_erp:
                    if stock_move_erp.product_id.id != record.product_id.id:
                        raise UserError('No se puede cambiar el producto de una línea ya comprometida.')
                    else:
                        stock_move_erp.write({
                            'quantity': record.product_uom_qty,
                            'uxb': record.product_packaging_id.qty or '',
                        })
                else:
                    vals['stock_erp'] = stock_erp.id
                    vals['sale_id'] = record.order_id.id
                    vals['sale_line_id'] = record.id
                    vals['partner_id'] = record.order_id.partner_id.id
                    vals['product_id'] = record.product_id.id
                    vals['quantity'] = record.product_uom_qty
                    vals['quantity_compromising'] = record.product_uom_qty
                    vals['uxb'] = record.product_packaging_id.qty or ''
                    vals['type'] = 'reserve'
                    self.env['stock.moves.erp'].create(vals)


    @api.onchange('product_id')
    def _onchange_product(self):
        for record in self:
            if record.product_id:
                stock_erp = self.env['stock.erp'].search([('product_id', '=', record.product_id.id)], limit=1)
                if stock_erp:
                    record.disponible_unidades = stock_erp.disponible_unidades
                    if record.disponible_unidades >= record.product_uom_qty:
                        record.is_available = True


                stock_move_erp = self.env['stock.moves.erp'].search([('sale_line_id', '=', record.id), ('type', '=', 'reserve')], limit=1)
                if stock_move_erp:
                    if stock_move_erp.product_id.id != record.product_id.id:
                        raise UserError('No se puede cambiar el producto de una línea ya comprometida.')
                    

    @api.onchange('product_uom_qty', 'product_packaging_id', 'product_packaging_qty')
    def _onchange_product_demand(self):
        for record in self:
            record.update_disponible_unidades()
            record.update_stock_erp()
            

    def update_stock_erp(self):
        for record in self:
            if not record.order_id.is_preselection_sale:
                if record.product_id and record.product_uom_qty > 0:
                    stock_move_erp = self.env['stock.moves.erp'].search([('sale_line_id', '=', record.id)])
                    stock_erp = stock_move_erp.stock_erp
                    old_demand = stock_move_erp.quantity
                    new_demand = record.product_uom_qty
                    disponible = stock_erp.fisico_unidades + stock_erp.enelagua_unidades - stock_erp.comprometido_unidades
                    if stock_move_erp:
                        if stock_move_erp.is_compromised:  # linea negra               

                            if new_demand > old_demand:
                                compromised_diff = new_demand - old_demand
                                if compromised_diff <= disponible:
                                    stock_move_erp.update_compromised(compromised_diff)
                                    #Agregado por TITO, no actualizaba la linea de la cantidad de stock_move_erp.
                                    stock_move_erp.quantity = new_demand
                                    stock_move_erp.quantity_compromising = new_demand - stock_move_erp.quantity_delivered

                                    # Actualizar comprometido total

                                    stock_erp.corregir_comprometido_total()
                                else:
                                    raise UserError(f'Para el producto: [{record.product_id.default_code}] {record.product_id.name} : Está intentando comprometer: {new_demand} unidades pero no hay disponible suficiente.')
                            
                            elif new_demand < old_demand:
                                compromised_diff = old_demand - new_demand
                                stock_erp.comprometido_unidades -= compromised_diff
                                stock_move_erp.quantity = new_demand                                
                                stock_move_erp.quantity_compromising = new_demand - stock_move_erp.quantity_delivered


                                # Actualizar comprometido total

                                stock_erp.corregir_comprometido_total()
                        else: # linea roja o amarilla
                            
                            if new_demand <= disponible:
                                stock_move_erp.quantity = new_demand                                
                                stock_move_erp.quantity_compromising = new_demand - stock_move_erp.quantity_delivered
                                stock_move_erp.is_compromised = True
                                record.is_available = True
                                record.is_compromised = True
                            else:                            
                                stock_move_erp.quantity = new_demand      
                                stock_move_erp.quantity_compromising = new_demand - stock_move_erp.quantity_delivered                      
                                record.is_available = False
    
    def update_disponible_unidades(self):
        for record in self:
            stock_erp = self.env['stock.erp'].search([('product_id', '=', record.product_id.id)], limit=1)
            if stock_erp:
                record.disponible_unidades = stock_erp.disponible_unidades
                
    def update_stock_erp_from_cancel(self, qty_product_uom):
        for record in self:
            if not record.order_id.is_preselection_sale:
                stock_move_erp = self.env['stock.moves.erp'].search([('sale_line_id', '=', record.id)], limit=1)
                if stock_move_erp:
                    stock_move_erp.write({
                        'quantity': qty_product_uom,
                        'quantity_compromising': 0,
                    })