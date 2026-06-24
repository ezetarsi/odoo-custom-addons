from odoo import models, fields, api
from collections import defaultdict
from odoo.exceptions import ValidationError
from odoo.tools import float_round
from datetime import date, datetime
import base64
import io
import xlsxwriter, logging
from . import excel
_logger = logging.getLogger(__name__)


class SaleOrderCancelPendingWizard(models.TransientModel):
    _name = 'sale.order.cancel.pending.wizard'
    _description = 'Wizard para cancelar pedidos de venta pendientes'

    partner_id = fields.Many2one('res.partner', string='Cliente', required=True)
    sale_order_ids = fields.Many2many('sale.order', string='Pedidos de Venta', required=True,
                                        domain="[('partner_id', '=', partner_id), ('state', 'not in', ['draft', 'cancel'])]")
    is_cancelled_total = fields.Boolean(string='Cancelar todas las lineas de los pedidos', default=False)
    sale_line_ids = fields.Many2many('sale.order.line', string='Lineas de Pedido de Venta', required=False,
                                        domain="[('order_id', 'in', sale_order_ids), ('state', 'not in', ['cancel', 'draft']), ('wms_line_state', '=', 'active'), ('product_uom_qty', '>', 0), ('product_uom_qty', '>', 'wms_qty_delivered')]")


    def action_line_total_order_ids(self):
        """
        Método para obtener todas las líneas de pedido de venta de los pedidos seleccionados.
        """
        self.ensure_one()

        if not self.sale_order_ids:
            raise ValidationError("Debe seleccionar al menos un pedido de venta.")

        sale_line_ids = self.env['sale.order.line'].search([
            ('order_id', 'in', self.sale_order_ids.ids),
            ('state', 'not in', ['cancel', 'draft']),
            ('wms_line_state', '=', 'active'),
        ])

        self.write({
            'sale_line_ids': [(6, 0, sale_line_ids.ids)]
        })

        return {
            'type': 'ir.actions.act_window',
            'name': 'Cancelar Pedidos de Venta Pendientes',
            'res_model': self._name,
            'view_mode': 'form',
            'res_id': self.id,
            'target': 'new',
            'context': dict(self.env.context),
        }
        
        
    def action_cancel_pending_orders(self):
        """
            Método para cancelar los pedidos de venta seleccionados.
        """
        self.ensure_one()
        if self.is_cancelled_total:
            sale_line_ids = self.env['sale.order.line'].search([
                ('order_id', 'in', self.sale_order_ids.ids),
                ('state', 'not in', ['cancel', 'draft']),
                ('wms_line_state', '=', 'active'),
                ('product_uom_qty', '>', 0),
                ('product_uom_qty', '>', 'wms_qty_delivered'),
            ])
        else:
            sale_line_ids = self.sale_line_ids
        for line in sale_line_ids:
            line.action_cancel_line()
        return {'type': 'ir.actions.act_window_close'}