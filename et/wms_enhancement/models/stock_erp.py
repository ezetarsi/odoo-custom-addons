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

class StockERP(models.Model):
    _inherit = 'stock.erp'
    
    product_moves_ids = fields.One2many(comodel_name="product.moves", inverse_name="stock_erp_id", string="Movimientos de Productos")
    season = fields.Selection(string='Temporada', selection=[
        ('t_nino_2026', 'Temporada Niño 2026'),
        ('t_nav_2026', 'Temporada Navidad 2026'),
    ], required=True, default='t_nino_2026', help='Seleccionar la temporada para el reporte')  
    
    date_start = fields.Datetime(string="Fecha de Inicio", default=fields.Datetime.now, required=True, help='Fecha de inicio para el reporte')
    date_end = fields.Datetime(string="Fecha de Fin", default=fields.Datetime.now, required=True, help='Fecha de fin para el reporte')
    qty_incoming = fields.Float(string="Cantidad Ingresadas", compute="_compute_qty_incoming")
    qty_delivered = fields.Float(string="Cantidad Entregadas", compute="_compute_qty_delivered")
    qty_internal = fields.Float(string="Cantidad Internas", compute="_compute_qty_internal")
    
    @api.depends('product_moves_ids')
    def _compute_qty_incoming(self):
        for record in self:
            if record.date_start and record.date_end:
                record.qty_incoming = sum(move.quantity for move in record.product_moves_ids if move.type == 'income' and record.date_start <= move.date <= record.date_end)
            else:
                record.qty_incoming = 0

    @api.depends('product_moves_ids')
    def _compute_qty_delivered(self):
        for record in self:
            if record.date_start and record.date_end:
                record.qty_delivered = sum(move.quantity for move in record.product_moves_ids if move.type == 'delivery' and record.date_start <= move.date <= record.date_end)
            else:
                record.qty_delivered = 0

    @api.depends('product_moves_ids')
    def _compute_qty_internal(self):
        for record in self:
            if record.date_start and record.date_end:
                record.qty_internal = sum(move.quantity for move in record.product_moves_ids if move.type == 'internal' and record.date_start <= move.date <= record.date_end)
            else:
                record.qty_internal = 0

    def action_update_comprometido(self):
        return
    
    @api.onchange('season')
    def _onchange_season(self):
        if self.season == 't_nino_2026':
            self.date_start = datetime(2026, 3, 1)
            self.date_end = datetime(2026, 9, 30)
        elif self.season == 't_nav_2026':
            self.date_start = datetime(2026, 10, 1)
            self.date_end = datetime(2027, 2, 28)


class StockMovesERPInherit(models.Model):
    _inherit = 'stock.moves.erp'
    
    origin = fields.Char(string="Pedido", compute="_compute_origin", store=True)
    preselection_id = fields.Many2one('wms.preselection')
    preselection_line_id = fields.Many2one('wms.preselection.line')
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
                record.verify_task_digip_sent(transfer_line)
                record.update_transfer_lines_available_sql(is_available=False)
        return res
    
    def compromised_stock(self):
        res = super().compromised_stock()
        self.update_transfer_lines_available_sql(is_available=True)
        return res
    
    def verify_task_digip_sent(self, transfer_line):
        task_line = self.env['wms.task.line'].search([('transfer_line_id', '=', transfer_line.id), 
                                                    ('task_id.state_preparation', 'not in', ['cancel', 'undone'])], limit=1)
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
            
    def action_open_wizard_update_stock_erp(self):
        return {
            'name': _('Actualizar Stock ERP'),
            'type': 'ir.actions.act_window',
            'res_model': 'stock.erp.update.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_stock_erp_id': self.stock_erp.id,
                'default_qty_fisica': self.stock_erp.fisico_unidades,
                'default_date': fields.Date.context_today(self),
            },
        }
            
    def update_transfer_lines_available_sql(self, is_available=True):
        TransferLine = self.env['wms.transfer.line']
        self.flush(['sale_line_id', 'preselection_line_id'])
        sale_line_ids = list(set(
            self.filtered(lambda r: r.sale_line_id).mapped('sale_line_id').ids
        ))

        preselection_line_ids = list(set(
            self.filtered(lambda r: not r.sale_line_id and r.preselection_line_id)
                .mapped('preselection_line_id').ids
        ))

        updated_transfer_line_ids = []
        if is_available:
            if sale_line_ids:
                self.env['sale.order.line'].browse(sale_line_ids).flush(['product_uom_qty'])
                self.env.cr.execute("""
                    UPDATE wms_transfer_line wtl
                    SET qty_demand = sol.product_uom_qty,
                        is_available = TRUE,
                        write_uid = %s,
                        write_date = NOW()
                    FROM sale_order_line sol
                    WHERE sol.id = wtl.sale_line_id
                    AND wtl.sale_line_id = ANY(%s::int[])
                    RETURNING 
                        wtl.id,
                        wtl.sale_line_id,
                        wtl.qty_demand,
                        wtl.is_available,
                        sol.product_uom_qty
                """, [
                    self.env.uid,
                    sale_line_ids,
                ])
                rows = self.env.cr.fetchall()
                updated_transfer_line_ids += [row[0] for row in rows]

            if preselection_line_ids:
                self.env['wms.preselection.line'].browse(preselection_line_ids).flush(['quantity'])
                self.env.cr.execute("""
                    UPDATE wms_transfer_line wtl
                    SET qty_demand = wpl.quantity,
                        is_available = TRUE,
                        write_uid = %s,
                        write_date = NOW()
                    FROM wms_preselection_line wpl
                    WHERE wpl.id = wtl.preselection_line_id
                    AND wtl.preselection_line_id = ANY(%s::int[])
                    RETURNING 
                        wtl.id,
                        wtl.preselection_line_id,
                        wtl.qty_demand,
                        wtl.is_available,
                        wpl.quantity
                """, [
                    self.env.uid,
                    preselection_line_ids,
                ])
                rows = self.env.cr.fetchall()
                updated_transfer_line_ids += [row[0] for row in rows]

        else:
            if sale_line_ids:
                self.env.cr.execute("""
                    UPDATE wms_transfer_line wtl
                    SET qty_demand = 0,
                        is_available = FALSE,
                        write_uid = %s,
                        write_date = NOW()
                    WHERE wtl.sale_line_id = ANY(%s::int[])
                    RETURNING 
                        wtl.id,
                        wtl.sale_line_id,
                        wtl.qty_demand,
                        wtl.is_available
                """, [
                    self.env.uid,
                    sale_line_ids,
                ])
                rows = self.env.cr.fetchall()
                updated_transfer_line_ids += [row[0] for row in rows]

            if preselection_line_ids:
                self.env.cr.execute("""
                    UPDATE wms_transfer_line wtl
                    SET qty_demand = 0,
                        is_available = FALSE,
                        write_uid = %s,
                        write_date = NOW()
                    WHERE wtl.preselection_line_id = ANY(%s::int[])
                    RETURNING 
                        wtl.id,
                        wtl.preselection_line_id,
                        wtl.qty_demand,
                        wtl.is_available
                """, [
                    self.env.uid,
                    preselection_line_ids,
                ])
                rows = self.env.cr.fetchall()
                updated_transfer_line_ids += [row[0] for row in rows]

        updated_transfer_line_ids = list(set(updated_transfer_line_ids))
        if updated_transfer_line_ids:
            TransferLine.invalidate_cache([
                'qty_demand',
                'is_available',
                'write_uid',
                'write_date',
            ], updated_transfer_line_ids)
        return updated_transfer_line_ids
    
    