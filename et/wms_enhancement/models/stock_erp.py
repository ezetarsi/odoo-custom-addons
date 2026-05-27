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

class StockERP(models.Model):
    _inherit = 'stock.erp'
    
        
    def action_update_comprometido(self):
        return
    


class StockMovesERPInherit(models.Model):
    _inherit = 'stock.moves.erp'
    
    origin = fields.Char(string="Pedido", compute="_compute_origin", store=True)
    preselection_id = fields.Many2one('wms.preselection')

    task_id = fields.Many2one(string="Tarea", comodel_name="wms.task")

    @api.depends('sale_id', 'preselection_id')
    def _compute_origin(self):
        for record in self:
            if record.sale_id:
                record.origin = record.sale_id.name
            elif record.preselection_id:
                record.origin = record.preselection_id.name
            else:
                record.origin = 'Sin origen'
                
    def unreserve_stock(self):
        res = super().unreserve_stock()
        for record in self:
            domain = []
            if record.sale_line_id:
                domain = [('sale_line_id', '=', record.sale_line_id.id)]
            elif record.preselection_line_id:
                domain = [('preselection_line_id', '=', record.preselection_line_id.id)]

            if not domain:
                continue
            
            transfer_line = self.env['wms.transfer.line'].search(domain, limit=1)
            if transfer_line:
                #record.verify_task_digip_sent(transfer_line)
                record.update_transfer_line_id(is_available=False, transfer_line=transfer_line)
        return res
    
    def compromised_stock(self):
        res = super().compromised_stock()
        for record in self:
            domain = []
            if record.sale_line_id:
                domain = [('sale_line_id', '=', record.sale_line_id.id)]
            elif record.preselection_line_id:
                domain = [('preselection_line_id', '=', record.preselection_line_id.id)]

            if not domain:
                continue

            transfer_line = self.env['wms.transfer.line'].search(domain, limit=1)
            if transfer_line:
                record.update_transfer_line_id(is_available=True, transfer_line=transfer_line)
        return res
    
    def verify_task_digip_sent(self, transfer_line):
        task_line = self.env['wms.task.line'].search([('transfer_line_id', '=', transfer_line.id), 
                                                    ('task_id.state_preparation', '!=', 'cancelled')], limit=1)
        if task_line:
            raise UserError(_("No se puede Liberar el stock porque este producto pertenece a la tarea %s que ya fue enviada a Digip") % task_line.task_id.name)

    def update_transfer_line_id(self, is_available, transfer_line):
        if is_available:
            if transfer_line.sale_line_id:
                transfer_line.qty_demand = transfer_line.sale_line_id.product_uom_qty
            elif transfer_line.preselection_line_id:
                transfer_line.qty_demand = transfer_line.preselection_line_id.quantity

            transfer_line.is_available = True
        else:
            transfer_line.qty_demand = 0
            transfer_line.is_available = False