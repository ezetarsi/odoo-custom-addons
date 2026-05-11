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
    


# class StockMovesERPInherit(models.Model):
#     _inherit = 'stock.moves.erp'
    
#     origin = fields.Char(string="Pedido", compute="_compute_origin")
#     preselection_id = fields.Many2one('wms.preselection')


#     @api.depends('sale_id', 'preselection_id')
#     def _compute_origin(self):
#         for record in self:
#             if record.sale_id:
#                 record.origin = record.sale_id.name
#             elif record.preselection_id:
#                 record.origin = record.preselection_id.name
#             else:
#                 record.origin = 'Sin origen'