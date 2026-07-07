# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError
import math
import re
from datetime import timedelta
import logging
_logger = logging.getLogger(__name__)

class SaleOrderTipoVentaWizard(models.TransientModel):
    _inherit = 'sale.order.tipo.venta.wizard'

            

    def action_confirm(self):
        #Validar
        for line in self.sale_id.order_line:
            if line.product_id and line.product_id.type == 'product' and line.wms_line_state == 'active':
                invoice_lines = self.env['account.move.line'].search([('sale_line_ids', 'in', line.id)])
                if invoice_lines:
                    invoice_draft = invoice_lines.filtered(lambda l: l.move_id.state == 'draft')
                    if invoice_draft:
                        raise UserError(_('No se puede cambiar el tipo de venta, ya que existen facturas en estado borrador relacionadas con este pedido. Por favor, publique o cancele las facturas antes de continuar.'))
                wms_taks_lines = self.env['wms.task.line'].search([('sale_line_id', '=', line.id), 
                                                                   ('task_id.state_preparation', 'not in', ['undone', 'cancel']),
                                                                   ('task_id.is_merge', '=', True)])
                if wms_taks_lines:
                    for wms_task_line in wms_taks_lines:
                        if wms_task_line.task_id.digip_state in ['remitido', 'received', 'completed']:
                            invoices = self.env['account.move'].search([
                                ('move_type', '=', 'out_invoice'),
                                ('state', '=', 'possted'),
                                '|',
                                ('task_id', '=', wms_task_line.task_id.id),
                                ('task_ids', 'in', wms_task_line.task_id.id),
                            ])
                            if invoices:
                                continue
                        else:
                            raise UserError(_('No se puede cambiar el tipo de venta, porque existe tareas mergeadas relacionadas con este pedido que no han sido remitidas, recibidas o completadas. Por favor, complete o cancele las tareas antes de continuar.'))
        return super(SaleOrderTipoVentaWizard, self).action_confirm()