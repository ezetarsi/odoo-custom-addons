from odoo import _, models, fields, api
from time import perf_counter
from odoo.exceptions import ValidationError
from odoo.tools.float_utils import float_compare
import logging
_logger = logging.getLogger(__name__)

class SaleOrderInherit(models.Model):
    _inherit = 'sale.order'


    transfer_id = fields.Many2one(string="Transferencia", comodel_name="wms.transfer", copy=False)
    preselection_id = fields.Many2one(string="Preselección", comodel_name="wms.preselection", copy=False)
    is_fraction = fields.Boolean(string="Es Fraccionado?", default=False, compute="_compute_is_fraction", copy=False)

    def action_open_wms_transfer(self):
       self.ensure_one()
       if not self.transfer_id:
           return False

       return {
           'type': 'ir.actions.act_window',
           'name': _('Transferencia WMS'),
           'res_model': 'wms.transfer',
           'view_mode': 'form',
           'res_id': self.transfer_id.id,
           'target': 'current',
        }

    def action_confirm(self):
        res = super().action_confirm()

        Transfer = self.env['wms.transfer']
        TransferLine = self.env['wms.transfer.line']
        for record in self:
            if record.transfer_id:
                continue

            transfer_vals = {
                'operation_type': 'outgoing',
                'partner_id': record.partner_id.id,
                'partner_address_id': record.partner_shipping_id.id or False,
                'sale_type': record.condicion_m2m.name or False,
                'sale_id': record.id,
                'state': 'pending',
                'company_id': record.company_id.id,
            }

            transfer_id = Transfer.create(transfer_vals)
            transfer_lines_list = []
            for line in record.order_line.filtered(lambda l: l.product_id and not l.display_type):
                qty_demand = line.product_uom_qty if line.is_compromised else 0
                transfer_lines_list.append({
                    'transfer_id': transfer_id.id,
                    'product_id': line.product_id.id,
                    'state': 'pending',
                    'invoice_state': 'no',
                    'sale_line_id': line.id,
                    'uxb': line.product_packaging_id.qty if line.product_packaging_id else False,
                    'qty_demand': qty_demand,
                })
            created_lines = TransferLine.create(transfer_lines_list)
            record.transfer_id = transfer_id.id
            created_lines.update_availability_sql()
        return res

    @api.depends('partner_id')
    def _compute_is_fraction(self):
        for record in self:
            tags = record.partner_id.category_id.mapped('name')
            record.is_fraction = 'Fraccionado' in tags

    def cancel_order(self):
        """
            Override del método de cancelación de pedido para cancelar la transferencia asociada.
                - Si el pedido tiene entregas asociadas, no se podrá cancelar.
        """
        for record in self:
            if record.transfer_id and record.transfer_id.state != 'no':
                record.transfer_id.action_cancel()
        res = super().cancel_order()                
        return res
                
    def write(self, vals):
        res = super().write(vals)
        company_id = False
        condicion_m2m = False
        partner_shipping_id = False
        if 'company_id' in vals:
            company_id = True
        if 'condicion_m2m' in vals:
            condicion_m2m = True
        if 'partner_shipping_id' in vals:
            partner_shipping_id = True
        if company_id or condicion_m2m or partner_shipping_id:
            self._actualizar_wms_transfer_task(company_id=company_id, condicion_m2m=condicion_m2m, partner_shipping_id=partner_shipping_id)
        return res
    
    def _actualizar_wms_transfer_task(self, company_id=False, condicion_m2m=False, partner_shipping_id=False):
        for record in self:
            vals_to_write_transfer = {}
            vals_to_write_task = {}
            if company_id:
                vals_to_write_transfer['company_id'] = record.company_id.id
                vals_to_write_transfer['origin'] = record.name
                vals_to_write_task['company_id'] = record.company_id.id
                vals_to_write_task['origin'] = record.name
            if condicion_m2m:
                vals_to_write_transfer['sale_type'] = record.condicion_m2m.name
                vals_to_write_task['invoicing_type'] = record.condicion_m2m.name
            if partner_shipping_id:
                vals_to_write_transfer['partner_address_id'] = record.partner_shipping_id.id
                vals_to_write_task['partner_address_id'] = record.partner_shipping_id.id
            #Actualizar company_id en wms.task
            transfers = self.env['wms.transfer'].search([('sale_id', '=', record.id)])
            if transfers:
                transfers.write(vals_to_write_transfer)
                transfers.mapped('task_ids').write(vals_to_write_task)
                
    def action_update_lines_wms_transfer_line(self):
        for record in self:
            for line in record.order_line:
                transfer_line_id = self.env['wms.transfer.line'].search([('sale_line_id', '=', line.id)], limit=1)
                if transfer_line_id:
                    _logger.warning(f"Linea de pedido {line.id} ya tiene linea de transferencia asociada, se omite la creación de linea de transferencia")
                    continue

                _logger.warning(f"Linea de pedido {line.id} no tiene linea de transferencia asociada, se crea la linea de transferencia")
                vals = {
                    'transfer_id': record.transfer_id.id,
                    'product_id': line.product_id.id,
                    'state': 'pending',
                    'invoice_state': 'no',
                    'sale_line_id': line.id,
                    'uxb': line.product_packaging_id.qty or False,
                    'qty_demand': line.product_uom_qty,
                }
                self.env['wms.transfer.line'].create(vals)
            
                
class SaleOrderLineInherit(models.Model):
    _inherit = 'sale.order.line'
    
    wms_qty_delivered = fields.Float(string="Cantidad Entregada")
    wms_qty_invoiced = fields.Float(string="Cantidad Facturada")


    def _action_launch_stock_rule(self, previous_product_uom_qty=False):
        return
    
    def write(self, vals):
        res = super().write(vals)
        if 'product_uom_qty' in vals or 'product_packaging_qty' in vals:
            #actualizar cantidad demandada en wms.transfer.line
            for line in self:
                line.update_wms_transfer_line()
        return res

    def update_wms_transfer_line(self):
        for line in self:
            transfer = line.order_id.transfer_id

            if not transfer:
                continue

            if line.display_type:
                continue

            line_tasks = self.env['wms.task.line'].search([('sale_line_id', '=', line.id)])
            active_task_lines = line_tasks.filtered(lambda t: t.task_id.state_preparation not in ['undone', 'cancel'])
            sent_task_lines = active_task_lines.filtered(lambda t: t.task_digip_state != 'no')
            precision = line.product_uom.rounding or 0.01
            if sent_task_lines:
                qty_task_sent = sum(sent_task_lines.mapped('quantity'))
                #qty_task_sent debe ser menor o igual a la cantidad de la línea, si no, no se puede modificar la cantidad
                if float_compare(line.product_uom_qty, qty_task_sent, precision_rounding=precision) < 0:
                    task_names = ', '.join(sent_task_lines.task_id.mapped('name'))
                    raise ValidationError(_(
                        "No se puede modificar la cantidad de la línea de pedido "
                        "porque ya tiene tarea %s enviada a DIGIP."
                    ) % task_names)

            qty_task = sum(active_task_lines.mapped('quantity'))
            if float_compare(line.product_uom_qty, qty_task, precision_rounding=precision) < 0:
                raise ValidationError(_(
                    "No se puede reducir la cantidad de la línea de pedido.\n\n"
                    "Cantidad nueva: %s\n"
                    "Cantidad ya asignada en tareas: %s"
                ) % (
                    line.product_uom_qty,
                    qty_task,
                ))

            transfer_line = self.env['wms.transfer.line'].search([
                ('sale_line_id', '=', line.id),
                ('transfer_id', '=', transfer.id),
                ('transfer_id.state', '!=', 'cancel'),
            ], limit=1)

            uxb = line.product_packaging_id.qty or 0
            if transfer_line:
                transfer_line.write({
                    'qty_demand': line.product_uom_qty,
                    'bultos': line.product_packaging_qty,
                    'uxb': uxb,
                })
                transfer_line.update_qty_pending_done_invoiced()
            else:
                # Si la línea se está anulando con cantidad 0, no crear línea WMS nueva
                if not line.product_uom_qty:
                    continue

                transfer_line = self.env['wms.transfer.line'].create({
                    'transfer_id': transfer.id,
                    'product_id': line.product_id.id,
                    'state': 'pending',
                    'invoice_state': 'no',
                    'sale_line_id': line.id,
                    'uxb': uxb,
                    'qty_demand': line.product_uom_qty,
                    'bultos': line.product_packaging_qty,
                })
                transfer_line.update_availability_sql()
                transfer_line.update_qty_pending_done_invoiced()

    def _check_line_unlink(self):
        non_removable_lines = super()._check_line_unlink()
        removable_lines = self.filtered(
            lambda line: line.state in ('sale', 'done')
            and not line.invoice_lines
            and not line.move_ids.filtered(lambda move: move.state == 'done')
        )

        invoiced_lines = self.sudo().filtered(lambda line: line.state in ('sale', 'done') and line.invoice_lines)
        if invoiced_lines:
            raise ValidationError(_(
                "No puede eliminar una línea de pedido que ya fue facturada."
            ))

        delivered_lines = self.sudo().filtered(
            lambda line: line.state in ('sale', 'done')
            and line.move_ids.filtered(lambda move: move.state == 'done')
        )
        if delivered_lines:
            raise ValidationError(_(
                "No puede eliminar una línea de pedido que ya fue entregada."
            ))

        self._check_wms_line_unlink()
        return non_removable_lines - removable_lines

    def _check_wms_line_unlink(self):
        WmsTaskLine = self.env['wms.task.line']
        for line in self:
            task_lines = WmsTaskLine.search([
                ('sale_line_id', '=', line.id),
                ('task_id.state_preparation', 'not in', ['undone', 'cancel']),
            ])

            if not task_lines:
                continue

            sent_task_lines = task_lines.filtered(lambda t: t.task_digip_state != 'no')
            if sent_task_lines:
                task_names = ', '.join(sent_task_lines.task_id.mapped('name'))
                raise ValidationError(_(
                    "No puede eliminar la línea de pedido porque tiene tareas "
                    "enviadas a DIGIP: %s."
                ) % task_names)

            task_names = ', '.join(task_lines.task_id.mapped('name'))
            raise ValidationError(_(
                "No puede eliminar la línea de pedido porque tiene tareas WMS "
                "asociadas: %s.\n\n"
                "Primero debe deshacer la tarea."
            ) % task_names)

    def unlink(self):
        non_removable_lines = self._check_line_unlink()
        removable_lines = self - non_removable_lines
        for line in removable_lines:
            line.move_ids.filtered(lambda move: move.state not in ('done', 'cancel'))._action_cancel()
            line.move_ids.filtered(lambda move: move.state != 'done').unlink()
            transfer_lines = self.env['wms.transfer.line'].search([('sale_line_id', '=', line.id)])
            for transfer_line in transfer_lines:
                if transfer_line.qty_done or transfer_line.qty_invoiced:
                    raise ValidationError(_(
                        "No puede eliminar la línea porque la línea WMS ya tiene "
                        "cantidad hecha o facturada."
                    ))

                transfer_line.unlink()
            
            line.order_id.message_post(body=_(
                "La línea de pedido '%s' ha sido eliminada."
            ) % line.name)
        return super().unlink()