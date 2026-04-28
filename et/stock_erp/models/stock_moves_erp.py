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
    # task_id = fields.One2many('wms.task', inverse_name='stock_move_erp', string="Tarea")
    product_id = fields.Many2one('product.product')
    quantity = fields.Integer("Comprometido")
    quantity_prepared = fields.Integer("Preparado", help="Lo que está enviado a Digip")
    quantity_delivered = fields.Integer("Entregado", help="Lo que ya está remitido")
    bultos = fields.Float(compute="_compute_bultos")
    uxb = fields.Integer()
    type = fields.Selection(selection=[('reserve', 'Reserva'), ('delivery', 'Entrega'), ('preparation', 'Preparación')])
    is_compromised = fields.Boolean(string="Comprometido", default=False)
    
    #SOLO PARA SABER QUE TRANSFERENCIAS ESTAN HECHAS O CANCELADAS
    # transfer_picking_ids = fields.Many2many(
    #     "stock.picking",
    #     compute="_compute_transfers",
    #     string="Transferencias (Remitos)",
    #     store=False,
    # )

    # transfer_quantity_done = fields.Integer(
    #     compute="_compute_transfers",
    #     string="Cantidad Hechas",
    #     store=True,
    # )
    # transfer_quantity_cancel = fields.Integer(
    #     compute="_compute_transfers",
    #     string="Cantidad Canceladas",
    #     store=True,
    # )
    # transfer_quantity_comprometida = fields.Integer(
    #     compute="_compute_transfers",
    #     string="Cantidad Comprometidas",
    #     store=True,
    # )

    # @api.depends(
    #     "sale_line_id",
    #     "product_id",
    #     "sale_line_id.move_ids",
    #     "sale_line_id.move_ids.state",
    #     "sale_line_id.move_ids.product_id",
    #     "sale_line_id.move_ids.picking_id",
    #     "sale_line_id.move_ids.picking_id.state",
    # )
    # def _compute_transfers(self):
    #     Picking = self.env["stock.picking"]
    #     for rec in self:
    #         pickings = Picking.browse()
    #         quantity_cancel = 0
    #         quantity_done = 0
    #         quantity_comprometida = 0
    #         if rec.sale_line_id and rec.type=='reserve':
    #             moves = rec.sale_line_id.move_ids

    #             # asegurar el producto (por si tu modelo permite inconsistencias)
    #             if rec.product_id:
    #                 moves = moves.filtered(lambda m: m.product_id.id == rec.product_id.id)

    #             # quedarnos con transferencias reales (y típicamente de salida)
    #             moves = moves.filtered(
    #                 lambda m: m.picking_id
    #                 and m.picking_id.picking_type_id.code == "outgoing"
    #             )
    #             # sacar del moves las cantidades canceladas y hechas
    #             for move in moves:
    #                 quantity_cancel += move.product_uom_qty if move.picking_id.state == "cancel" else 0
    #                 quantity_comprometida += move.product_uom_qty if move.picking_id.state not in ["cancel", "done"] else 0
    #                 quantity_done += move.product_uom_qty if move.picking_id.state == "done" else 0
                    

    #             # pickings únicos
    #             picking_ids = list(set(moves.mapped("picking_id").ids))
    #             pickings = Picking.browse(picking_ids)

    #         rec.transfer_picking_ids = [(6, 0, pickings.ids)]
    #         rec.transfer_quantity_done = quantity_done
    #         rec.transfer_quantity_cancel = quantity_cancel
    #         rec.transfer_quantity_comprometida = quantity_comprometida

    # def action_view_transfers(self):
    #     self.ensure_one()
    #     return {
    #         "name": "Transferencias",
    #         "type": "ir.actions.act_window",
    #         "res_model": "stock.picking",
    #         "view_mode": "tree,form",
    #         "domain": [("id", "in", self.transfer_picking_ids.ids)],
    #     }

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