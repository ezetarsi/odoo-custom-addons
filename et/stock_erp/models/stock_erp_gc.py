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

class StockERPGC(models.Model):
    _name = 'stock.erp.gc'
    _description = 'Stock ERP GC'

    name = fields.Char(compute='_compute_name')
    move_lines = fields.One2many('stock.moves.erp.gc', 'stock_erp_gc')
    product_id = fields.Many2one('product.product', string='Producto', required=True)
    product_code = fields.Char(string="Código", compute="_compute_product_info", store=True)
    product_name = fields.Char(string='Producto', compute="_compute_product_info", store=True)
    product_brand_id = fields.Many2one('product.brand', string='Marca', related='product_id.product_brand_id', store=True)
    product_category = fields.Many2one('product.category', string="Categoría", compute="_compute_category_id", store=True)
    uxb = fields.Integer('UxB', default=0)
    
    unidades = fields.Integer(string="Unidades")
    


    def create_initial_products(self):
        wms_preselection = self.env['wms.preselection']
        vals_list = []
        
            
    def increase_fisico_unidades(self, quantity):
        for record in self:
            record.fisico_unidades += quantity


    def decrease_fisico_unidades(self, quantity):
        for record in self:
            if quantity <= record.fisico_unidades:
                record.fisico_unidades -= quantity
            else: 
                raise UserError(f'Para el producto: [{record.product_id.default_code}] {record.product_id.name}, tiene {record.fisico_unidades} unidades y quiere entregar {quantity} unidades. El resultado no puede ser negativo')


    @api.depends('product_id')
    def _compute_name(self):
        for record in self:
            if record.product_id:
                record.name = f'[{record.product_id.default_code}] {record.product_id.name}'
            else: record.name = record.id


    @api.depends('product_id')
    def _compute_category_id(self):
        for record in self:
            if record.product_id:
                record.product_category = record.product_id.categ_id.parent_id.id


    @api.depends('product_id')
    def _compute_product_info(self):
        for record in self:
            if record.product_id:
                record.product_code = record.product_id.default_code
                record.product_name = record.product_id.name