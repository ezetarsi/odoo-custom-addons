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
        for record in self:
            # Tomo reservas activas.
            # Si querés también recalcular deliveries ya pasadas, agregá type in ('reserve', 'delivery')
            reserve_moves = record.move_lines.filtered(
                lambda m: m.type == 'reserve' and m.sale_line_id
            )

            for move in reserve_moves:
                sale_line = move.sale_line_id
                cantidad_venta = sale_line.product_uom_qty or 0

                wms_task_lines = self.env['wms.task.line'].search([
                    ('sale_line_id', '=', sale_line.id),
                    ('task_id.type', '=', 'preparation'),
                    ('task_id.state_preparation', '!=', 'cancel'),
                    ('task_id.digip_state', '!=', 'no'),
                ])

                cantidad_remitida = 0
                cantidad_en_preparacion = 0

                for wms_line in wms_task_lines:
                    qty_picked = wms_line.quantity_picked or 0

                    if wms_line.task_id.digip_state == 'remitido':
                        cantidad_remitida += qty_picked
                    else:
                        cantidad_en_preparacion += qty_picked

                # Seguridad: no permitir entregado mayor a lo vendido
                if cantidad_remitida > cantidad_venta:
                    cantidad_remitida = cantidad_venta

                cantidad_pendiente = cantidad_venta - cantidad_remitida

                # Está totalmente remitido cuando:
                # 1) hay líneas WMS
                # 2) todo lo vendido está remitido
                totalmente_remitido = bool(wms_task_lines) and cantidad_remitida >= cantidad_venta

                if totalmente_remitido:
                    move.write({
                        'quantity': 0,
                        'quantity_delivered': cantidad_venta,
                        'quantity_prepared': 0,
                        'is_compromised': False,
                        'type': 'delivery',
                    })

                    sale_line.write({
                        'is_compromised': False,
                        'is_available': False,
                    })

                else:
                    move.write({
                        'quantity': cantidad_pendiente,
                        'quantity_delivered': cantidad_remitida,
                        'quantity_prepared': cantidad_en_preparacion,
                        'is_compromised': cantidad_pendiente > 0,
                        'type': 'reserve',
                    })

                    sale_line.write({
                        'is_compromised': cantidad_pendiente > 0,
                        'is_available': False if (cantidad_remitida or cantidad_en_preparacion) else sale_line.is_available,
                    })

            # Recalcular comprometido real del producto.
            # Solo quedan comprometidas las reservas pendientes.
            total_comprometido = sum(
                move.quantity
                for move in record.move_lines
                if move.type == 'reserve'
                and move.is_compromised
                and move.sale_line_id
                and not move.sale_line_id.is_cancelled
            )

            record.comprometido_unidades = total_comprometido