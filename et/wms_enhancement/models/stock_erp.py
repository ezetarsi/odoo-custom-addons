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
    


class StockMovesERP(models.Model):
    _inherit = 'stock.moves.erp'
    
    preselection_id = fields.Many2one('wms.preselection')