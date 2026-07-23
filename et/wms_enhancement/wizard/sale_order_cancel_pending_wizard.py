from odoo import models, fields, api
from collections import defaultdict
from odoo.exceptions import ValidationError
from odoo.tools import float_compare
from datetime import date, datetime
import logging
from . import excel
_logger = logging.getLogger(__name__)


class SaleOrderCancelPendingWizard(models.TransientModel):
    _name = 'sale.order.cancel.pending.wizard'
    _description = 'Wizard para cancelar pedidos de venta pendientes'

    partner_id = fields.Many2one('res.partner', string='Cliente', required=True)
    sale_order_ids = fields.Many2many('sale.order', string='Pedidos de Venta', required=True, 
        domain="[('partner_id', '=', partner_id), ('state', 'not in', ['draft', 'cancel'])]"
    )
    is_cancelled_total = fields.Boolean(string='Cancelar todas las lineas de los pedidos', default=False)
    sale_line_ids = fields.Many2many('sale.order.line', string='Lineas de Pedido de Venta', required=False,
        domain="[('order_id', 'in', sale_order_ids), ('state', 'not in', ['cancel', 'draft']), ('wms_line_state', '=', 'active')]"
    )


    def _get_pending_sale_lines(self):
        """
        Devuelve solo líneas activas donde todavía queda cantidad pendiente:
        product_uom_qty > wms_qty_delivered
        """
        self.ensure_one()

        lines = self.env['sale.order.line'].search([
            ('order_id', 'in', self.sale_order_ids.ids),
            ('state', 'not in', ['cancel', 'draft']),
            ('wms_line_state', '=', 'active'),
            ('product_uom_qty', '>', 0),
        ])
        
        for line in lines:
            #FILTRAR TAREA SI ESTA ENVIADO,REMITIO, RECIBIDA
            task_line_ids = self.env['wms.task.line'].search([
                ('sale_line_id', '=', line.id),
                ('task_id.state_preparation', 'not in', ['cancel', 'undone'])])
            
            if task_line_ids:
                product_uom_qty = line.product_uom_qty
                qty_sent = sum(task_line_ids.filtered(lambda l: l.task_id.digip_state in ['no', 'sent', 'pending', 'preparation']).mapped('quantity')) #EJEMPLO: 10
                qty_delivered = sum(task_line_ids.filtered(lambda l: l.task_id.digip_state in ['remitido', 'completed', 'received']).mapped('quantity_picked')) #EJEMPLO: 5
                qty_sent_delivered = qty_sent + qty_delivered
                
                if qty_sent_delivered == product_uom_qty:
                    lines -= line
        return lines

    def action_line_total_order_ids(self):
        """
        Trae solo las líneas que tienen pendiente WMS.
        """
        self.ensure_one()

        if not self.sale_order_ids:
            raise ValidationError("Debe seleccionar al menos un pedido de venta.")

        sale_line_ids = self._get_pending_sale_lines()

        if not sale_line_ids:
            raise ValidationError("No hay líneas pendientes para cancelar.")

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
        Cancela solo las líneas pendientes.
        Si is_cancelled_total está marcado, busca todas las pendientes.
        Si no, usa las seleccionadas manualmente.
        """
        self.ensure_one()

        if self.is_cancelled_total:
            sale_line_ids = self._get_pending_sale_lines()
        else:
            sale_line_ids = self.sale_line_ids

        if not sale_line_ids:
            raise ValidationError("No hay líneas pendientes para cancelar.")

        for line in sale_line_ids:
            line.action_cancel_line()

        return {'type': 'ir.actions.act_window_close'}