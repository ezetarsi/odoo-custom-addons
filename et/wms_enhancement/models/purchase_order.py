from odoo import _, models, fields, api
from time import perf_counter
from odoo.exceptions import ValidationError
from odoo.tools.float_utils import float_compare
import logging
_logger = logging.getLogger(__name__)

class PurchaseOrderInherit(models.Model):
    _inherit = 'purchase.order'


    transfer_id = fields.Many2one(string="Transferencia", comodel_name="wms.transfer", copy=False)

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
       
    def _create_picking(self):
        """
            Impide crear recepciones y movimientos de stock
            al aprobar/confirmar la orden de compra.
        """
        return True       

    def button_confirm(self):
        res = super().button_confirm()

        Transfer = self.env['wms.transfer']
        TransferLine = self.env['wms.transfer.line']
        for record in self:
            if record.transfer_id:
                continue

            transfer_vals = {
                'operation_type': 'incoming',
                'partner_id': record.partner_id.id,
                'partner_address_id': record.partner_id.id,
                'purchase_id': record.id,
                'origin': record.name,
                'state': 'pending',
                'company_id': record.company_id.id,
            }

            transfer_id = Transfer.create(transfer_vals)
            transfer_lines_list = []
            for line in record.order_line.filtered(lambda l: l.product_id and not l.display_type):
                qty_demand = line.product_uom_qty
                transfer_lines_list.append({
                    'transfer_id': transfer_id.id,
                    'product_id': line.product_id.id,
                    'state': 'pending',
                    'invoice_state': 'no',
                    'purchase_line_id': line.id,
                    'uxb': line.product_packaging_id.qty if line.product_packaging_id else False,
                    'qty_demand': qty_demand,
                })
            created_lines = TransferLine.create(transfer_lines_list)
            record.transfer_id = transfer_id.id
            #INICIALIZAR qty_pending, SI NO LA TRANSFERENCIA NO PUEDE GENERAR TAREAS
            created_lines.update_qty_pending_done_invoiced_batch()
        return res

    def button_cancel(self):
        """
            Override del método de cancelación de pedido para cancelar la transferencia asociada.
                - Si el pedido tiene entregas asociadas, no se podrá cancelar.
        """
        for record in self:
            if record.transfer_id and record.transfer_id.state != 'no':
                record.transfer_id.action_cancel()
        res = super().button_cancel()                
        return res
                
    def write(self, vals):
        res = super().write(vals)
        company_id = False
        if 'company_id' in vals:
            company_id = vals['company_id']
        if company_id:
            self._actualizar_wms_transfer_task(company_id=company_id)
        return res
    
    def _actualizar_wms_transfer_task(self, company_id=False):
        for record in self:
            vals_to_write_transfer = {}
            vals_to_write_task = {}
            if company_id:
                vals_to_write_transfer['company_id'] = company_id
                vals_to_write_transfer['origin'] = record.name
                vals_to_write_task['company_id'] = company_id
                vals_to_write_task['origin'] = record.name
            #Actualizar company_id en wms.task
            transfers = self.env['wms.transfer'].search([('purchase_id', '=', record.id)])
            if transfers:
                transfers.write(vals_to_write_transfer)
                transfers.mapped('task_ids').write(vals_to_write_task)
                
    def action_update_lines_wms_transfer_line(self):
        for record in self:
            created_lines = self.env['wms.transfer.line']
            for line in record.order_line:
                transfer_line_id = self.env['wms.transfer.line'].search([('purchase_line_id', '=', line.id)], limit=1)
                if transfer_line_id:
                    continue

                vals = {
                    'transfer_id': record.transfer_id.id,
                    'product_id': line.product_id.id,
                    'state': 'pending',
                    'invoice_state': 'no',
                    'purchase_line_id': line.id,
                    'uxb': line.product_packaging_id.qty or False,
                    'qty_demand': line.product_uom_qty,
                }
                created_lines |= self.env['wms.transfer.line'].create(vals)

            if created_lines:
                created_lines.update_qty_pending_done_invoiced_batch()

    def action_update_wms_qty_received(self):
        """
            Recalcula qty_received desde las tareas WMS.
            Util para pedidos ya confirmados antes de este cambio, donde
            qty_received_method quedo en 'stock_moves' y nunca se actualizo.
        """
        for record in self:
            lines = record.order_line.filtered(lambda l: not l.display_type)
            if not lines:
                continue
            #FORZAR EL RECALCULO DEL METODO: es un campo almacenado y las lineas
            #viejas quedaron con 'stock_moves'.
            lines._compute_qty_received_method()
            lines.flush(['qty_received_method'])
            lines._recompute_wms_qtys_from_tasks()

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Cantidades WMS'),
                'message': _('Se recalcularon las cantidades recibidas.'),
                'type': 'success',
                'sticky': False,
            }
        }

class PurchaseOrderLineInherit(models.Model):
    _inherit = 'purchase.order.line'
    
    @api.model
    def create(self, vals):
        line = super().create(vals)
        line.update_wms_transfer_line()
        return line

    def write(self, vals):
        if self.env.context.get('skip_wms_update'):
            return super().write(vals)

        fields_wms = {'product_uom_qty', 'product_packaging_qty'}
        check_wms = bool(fields_wms.intersection(vals.keys()))
        old_values = {}
        if check_wms:
            for line in self:
                old_values[line.id] = {
                    'product_uom_qty': line.product_uom_qty,
                    'product_packaging_qty': line.product_packaging_qty,
                }

        res = super().write(vals)

        if check_wms:
            lines_to_update = self.env['purchase.order.line']

            for line in self:
                old = old_values.get(line.id, {})

                qty_changed = float_compare(
                    line.product_uom_qty or 0.0,
                    old.get('product_uom_qty') or 0.0,
                    precision_rounding=line.product_uom.rounding or 0.01
                ) != 0

                packaging_changed = float_compare(
                    line.product_packaging_qty or 0.0,
                    old.get('product_packaging_qty') or 0.0,
                    precision_digits=2
                ) != 0

                if qty_changed or packaging_changed:
                    lines_to_update |= line

            if lines_to_update:
                lines_to_update.with_context(skip_wms_update=True).update_wms_transfer_line()
        return res        

    def update_wms_transfer_line(self):
        for line in self:
            
            transfer = line.order_id.transfer_id
            if not transfer:
                continue

            if line.display_type:
                continue

            transfer_line = self.env['wms.transfer.line'].search([
                ('purchase_line_id', '=', line.id),
                ('transfer_id', '=', transfer.id),
                ('transfer_id.state', '!=', 'cancel'),
            ], limit=1)

            uxb = line.product_packaging_id.qty or 0

            # # Si la línea está inactiva, WMS debe quedar en 0
            # if line.wms_line_state == 'cancel':
            #     if transfer_line:
            #         transfer_line.write({
            #             'qty_demand': 0,
            #             'qty_pending': 0,
            #             'qty_preparation': 0,
            #             'bultos': 0,
            #             'uxb': uxb,
            #             'is_available': False,
            #         })
            #         transfer_line.update_qty_pending_done_invoiced()
            #     return

            # Línea activa: validaciones normales
            line_tasks = self.env['wms.task.line'].search([('purchase_line_id', '=', line.id)])
            active_task_lines = line_tasks.filtered(lambda t: t.task_id.state_preparation not in ['undone', 'cancel'])
            sent_task_lines = active_task_lines.filtered(lambda t: t.task_digip_state != 'no')
            precision = line.product_uom.rounding or 0.01
            if sent_task_lines:
                qty_task_sent = sum(sent_task_lines.mapped('quantity'))

                if float_compare(line.product_uom_qty, qty_task_sent, precision_rounding=precision) < 0:
                    task_names = ', '.join(sent_task_lines.mapped('task_id.name'))
                    raise ValidationError(_(
                        "No se puede modificar la cantidad de la línea de pedido "
                        "porque ya tiene tarea enviada a DIGIP: %s."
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

            if transfer_line:
                transfer_line.write({
                    'qty_demand': line.product_uom_qty,
                    'bultos': line.product_packaging_qty,
                    'uxb': uxb,
                })
                transfer_line.update_qty_pending_done_invoiced()
            else:
                if not line.product_uom_qty:
                    continue

                transfer_line = self.env['wms.transfer.line'].create({
                    'transfer_id': transfer.id,
                    'product_id': line.product_id.id,
                    'state': 'pending',
                    'invoice_state': 'no',
                    'purchase_line_id': line.id,
                    'uxb': uxb,
                    'qty_demand': line.product_uom_qty,
                    'bultos': line.product_packaging_qty,
                })
                transfer_line.update_availability_sql()
                transfer_line.update_qty_pending_done_invoiced()

    def action_cancel_line(self):
        for line in self:
            if line.display_type:
                continue

            if line.wms_line_state == 'cancel':
                raise ValidationError(_("La línea ya está cancelada."))

            transfer_line = False
            if line.order_id.transfer_id:
                transfer_line = self.env['wms.transfer.line'].search([
                    ('purchase_line_id', '=', line.id),
                    ('transfer_id', '=', line.order_id.transfer_id.id),
                    ('transfer_id.state', '!=', 'cancel'),
                ], limit=1)

            active_task_lines = self.env['wms.task.line'].search([('purchase_line_id', '=', line.id),
                                                                ('task_id.state_preparation', 'not in', ['undone', 'cancel'])])

            complet_task_lines = active_task_lines.filtered(lambda t: t.task_digip_state in ['remitido', 'received', 'completed'])
            sent_task_lines = active_task_lines.filtered(lambda t: t.task_digip_state in ['sent', 'pending', 'preparation'])
            not_sent_task_lines = active_task_lines.filtered(lambda t: t.task_digip_state == 'no')

            qty_complet_task = sum(complet_task_lines.mapped('quantity_picked'))
            qty_not_sent_task = sum(not_sent_task_lines.mapped('quantity'))

            if sent_task_lines:
                task_names = ', '.join(sent_task_lines.mapped('task_id.name'))
                raise ValidationError(_(
                    "No se puede cancelar la línea de pedido porque tiene tareas enviadas a DIGIP: %s."
                ) % task_names)

            qty_to_keep = qty_complet_task + qty_not_sent_task
            qty_product_uom = line.product_uom_qty - qty_to_keep
            # Cancela o elimina tareas no enviadas a DIGIP
            line._cancel_not_sent_wms_task_qty(not_sent_task_lines)
            # CASO 1: no hay nada firme, se cancela toda la línea
            if qty_to_keep <= 0:
                old_qty = line.product_uom_qty

                line.with_context(skip_wms_update=True).write({
                    'wms_qty_antigued': old_qty,
                    'wms_line_state': 'cancel',
                    'product_uom_qty': 0,
                    'product_packaging_qty': 0,
                })
                #quitar el stock
                line.action_release_stock()

                if transfer_line:
                    transfer_line.write({
                        'qty_demand': 0,
                        'qty_pending': 0,
                        'qty_preparation': 0,
                        'qty_done': 0,
                        'qty_invoiced': 0,
                        'bultos': 0,
                        'is_available': False,
                    })

                line.order_id.message_post(body=_(
                    "La línea de pedido '%s' fue cancelada completamente. "
                    "Cantidad anterior: %s."
                ) % (
                    line.name,
                    old_qty,
                ))

                stock_erp = self.env['stock.erp'].search([('product_id', '=', line.product_id.id)], limit=1)
                if stock_erp:
                    stock_erp.corregir_comprometido_total()
                continue

            # CASO 2: hay parte entregada, se conserva esa cantidad
            line.with_context(skip_wms_update=True).write({
                'product_uom_qty': qty_product_uom,
            })
            stock_erp = self.env['stock.erp'].search([('product_id', '=', line.product_id.id)], limit=1)
            if stock_erp:
                stock_erp.corregir_comprometido_total()
            # Actualizar el stock por la reducción de cantidad
            line.update_stock_erp_from_cancel(qty_product_uom)
            if transfer_line:
                transfer_line.write({
                    'qty_demand': qty_product_uom,
                })
                transfer_line.update_qty_pending_done_invoiced()

            line.order_id.message_post(body=_(
                "Se canceló el saldo pendiente de la línea '%s'. "
                "Cantidad anterior: %s. Nueva cantidad: %s. Cantidad cancelada: %s."
            ) % (
                line.name,
                line.product_uom_qty,
                qty_product_uom,
                qty_to_keep,
            ))

        return True
    
    def _cancel_not_sent_wms_task_qty(self, not_sent_task_lines):
        self.ensure_one()

        if not not_sent_task_lines:
            return True

        for task_line in not_sent_task_lines:
            task = task_line.task_id
            line_qty = task_line.quantity
    
            if line_qty > 0:
                product_name = self.product_id.default_code or self.product_id.name
                task_line.with_context(skip_wms_recalc=True).unlink()
                task.message_post(body=_("Se canceló la cantidad %s del producto '%s' en la tarea '%s' debido a la cancelación de la línea de pedido.") % (
                    line_qty,
                    product_name,
                    task.name,
                ))

            if task and not task.task_line_ids:
                task.write({
                    'state_preparation': 'cancel',
                })
                task.message_post(body=_("La tarea '%s' fue cancelada automáticamente porque la línea de pedido asociada fue cancelada.") % task.name)
        return True
    
    @api.depends('product_id.purchase_method', 'product_id.type', 'order_id.transfer_id')
    def _compute_qty_received_method(self):
        """
            `_create_picking` esta anulado en este modulo, por lo que las lineas
            gestionadas por una transferencia WMS nunca generan stock.move y el
            metodo 'stock_moves' dejaria qty_received siempre en 0.
            Se fuerza 'manual' para que la recepcion WMS pueda escribir el valor.
        """
        super()._compute_qty_received_method()
        for line in self.filtered(lambda l: not l.display_type):
            if line.order_id.transfer_id:
                line.qty_received_method = 'manual'

    def _recompute_wms_qtys_from_tasks(self):
        """
            Recalcula qty_received de la linea de compra a partir de lo
            efectivamente pickeado en las tareas WMS de recepcion.
            No suma incrementalmente: siempre recalcula el total desde
            wms.task.line para evitar duplicados si se ejecuta mas de una vez.
        """
        lines = self.filtered(lambda l: not l.display_type)
        if not lines:
            return True

        TaskLine = self.env['wms.task.line']
        done_states = ('received', 'remitido', 'completed')
        inactive_states = ('cancel', 'undone')

        received_by_line = dict.fromkeys(lines.ids, 0.0)

        # -----------------------------
        # RECIBIDO
        # -----------------------------
        received_data = TaskLine.read_group(
            domain=[
                ('purchase_line_id', 'in', lines.ids),
                ('task_id.state_preparation', 'not in', inactive_states),
                ('task_id.digip_state', 'in', done_states),
            ],
            fields=['purchase_line_id', 'quantity_picked:sum'],
            groupby=['purchase_line_id'],
            lazy=False,
        )

        for row in received_data:
            group = row.get('purchase_line_id')
            if group:
                received_by_line[group[0]] = row.get('quantity_picked') or 0.0

        precision = self.env['decimal.precision'].precision_get('Product Unit of Measure')
        for line in lines:
            # Las tareas WMS trabajan en la UoM del producto (qty_demand se carga
            # desde product_uom_qty), pero qty_received esta expresado en la UoM
            # de compra.
            qty = received_by_line.get(line.id, 0.0)
            if line.product_id and line.product_uom and line.product_id.uom_id != line.product_uom:
                qty = line.product_id.uom_id._compute_quantity(qty, line.product_uom)

            if float_compare(line.qty_received, qty, precision_digits=precision) == 0:
                continue

            line.qty_received = qty

        return True
