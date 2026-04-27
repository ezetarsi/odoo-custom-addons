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
    #     for record in self:
    #         if record.move_lines:
    #             for move in record.move_lines:
    #                 if move.type == 'reserve':
    #                     wms_task_line = self.env['wms.task.line'].search([('sale_line_id', '=', move.sale_line_id.id)], limit=1)
    #                     if wms_task_line and wms_task_line.task_id.type=='preparation':
    #                         if wms_task_line.quantity_picked == move.quantity:
    #                             if wms_task_line.task_id.digip_state=='remitido' and wms_task_line.task_id.state_preparation != 'cancel':
    #                                 move.type = 'delivery'
    #                         elif wms_task_line.task_id.digip_state=='remitido' and wms_task_line.task_id.state_preparation != 'cancel' and wms_task_line.quantity_picked > 0:
    #                             vals = {
    #                                 'type': 'delivery',
    #                                 'sale_line_id': move.sale_line_id.id,
    #                                 'quantity': wms_task_line.quantity_picked,
    #                                 'product_id': move.product_id.id,
    #                                 'stock_erp': record.id,
    #                                 'sale_id': move.sale_id.id,
    #                             }
    #                             self.env['stock.moves.erp'].create(vals)
    #                             move.quantity -= wms_task_line.quantity_picked

    #             #actualizar el campo comprometido
    #             total_comprometido = sum(move.quantity for move in record.move_lines if move.type == 'reserve')
    #             record.comprometido_unidades = total_comprometido
    