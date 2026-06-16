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
            record.is_fraction = 'PRE' in tags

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
                    continue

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
    
    wms_qty_delivered = fields.Float(string="Cantidad Entregada", copy=False)
    wms_qty_invoiced = fields.Float(string="Cantidad Facturada", copy=False)
    wms_qty_antigued = fields.Float(string="Cantidad Anterior", copy=False)
    wms_line_state = fields.Selection([
            ('cancel', 'Cancelado'),
            ('active', 'Activo')
        ],
        string="Estado Línea venta", 
        default='active', copy=False, 
        index=True
    )


    def _get_qty_to_keep_from_wms_tasks(self, task_lines):
        qty_to_keep = 0

        done_states = ['remitido', 'received', 'completed']

        for task_line in task_lines:
            digip_state = task_line.task_digip_state or task_line.task_id.digip_state

            if digip_state == 'no':
                continue

            if digip_state in done_states:
                qty_to_keep += task_line.quantity_picked or 0
            else:
                qty_to_keep += task_line.quantity or 0

        return qty_to_keep

    def _action_launch_stock_rule(self, previous_product_uom_qty=False):
        return
    
    @api.model
    def create(self, vals):
        line = super().create(vals)
        line.update_wms_transfer_line()
        return line

    def write(self, vals):
        res = super().write(vals)

        if (not self.env.context.get('skip_wms_update') and
            ('product_uom_qty' in vals or 'product_packaging_qty' in vals or 'product_packaging_id' in vals 
            or 'wms_line_state' in vals)
        ):
            self.update_wms_transfer_line()
        return res

    def update_wms_transfer_line(self):
        for line in self:
            
            transfer = line.order_id.transfer_id
            if not transfer:
                continue

            if line.display_type:
                continue

            transfer_line = self.env['wms.transfer.line'].search([
                ('sale_line_id', '=', line.id),
                ('transfer_id', '=', transfer.id),
                ('transfer_id.state', '!=', 'cancel'),
            ], limit=1)

            uxb = line.product_packaging_id.qty or 0

            # Si la línea está inactiva, WMS debe quedar en 0
            if line.wms_line_state == 'cancel':
                if transfer_line:
                    transfer_line.write({
                        'qty_demand': 0,
                        'qty_pending': 0,
                        'qty_preparation': 0,
                        'bultos': 0,
                        'uxb': uxb,
                        'is_available': False,
                    })
                    transfer_line.update_qty_pending_done_invoiced()
                return

            # Línea activa: validaciones normales
            line_tasks = self.env['wms.task.line'].search([('sale_line_id', '=', line.id)])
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
                    'sale_line_id': line.id,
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

            transfer = line.order_id.transfer_id

            transfer_line = False
            if transfer:
                transfer_line = self.env['wms.transfer.line'].search([
                    ('sale_line_id', '=', line.id),
                    ('transfer_id', '=', transfer.id),
                    ('transfer_id.state', '!=', 'cancel'),
                ], limit=1)

            active_task_lines = self.env['wms.task.line'].search([
                ('sale_line_id', '=', line.id),
                ('task_id.state_preparation', 'not in', ['undone', 'cancel']),
            ])

            sent_task_lines = active_task_lines.filtered(
                lambda t: t.task_digip_state != 'no'
            )

            qty_sent_digip = line._get_qty_to_keep_from_wms_tasks(sent_task_lines)
            qty_invoiced = line.qty_invoiced or 0
            qty_delivered = line.qty_delivered or 0

            qty_done_wms = transfer_line.qty_done if transfer_line else 0
            qty_invoiced_wms = transfer_line.qty_invoiced if transfer_line else 0

            qty_to_keep = max(
                qty_invoiced,
                qty_delivered,
                qty_sent_digip,
                qty_done_wms,
                qty_invoiced_wms,
            )

            qty_current = line.product_uom_qty or 0

            if qty_to_keep >= qty_current:
                raise ValidationError(_(
                    "No se puede cancelar la línea porque hay una Tarea o movimiento que impide la cancelación.\n\n"
                    "Cantidad actual: %s\n"
                    "Cantidad mínima a conservar: %s"
                ) % (
                    qty_current,
                    qty_to_keep,
                ))

            qty_to_cancel = qty_current - qty_to_keep

            # Cancela o reduce tareas WMS NO enviadas a DIGIP
            line._cancel_not_sent_wms_task_qty(qty_to_cancel)

            # Cancela movimientos de stock pendientes de Odoo
            pending_moves = line.move_ids.filtered(
                lambda move: move.state not in ('done', 'cancel')
            )
            if pending_moves:
                pending_moves._action_cancel()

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
                        'bultos': 0,
                        'is_available': False,
                    })
                    transfer_line.update_qty_pending_done_invoiced()

                line.order_id.message_post(body=_(
                    "La línea de pedido '%s' fue cancelada completamente. "
                    "Cantidad anterior: %s."
                ) % (
                    line.name,
                    old_qty,
                ))

                continue

            # CASO 2: hay parte firme, se conserva esa cantidad
            line.with_context(skip_wms_update=True).write({
                'product_uom_qty': qty_to_keep,
                'wms_line_state': 'active',
            })
            
            # Actualizar el stock por la reducción de cantidad
            line.update_stock_erp()
            if transfer_line:
                transfer_line.write({
                    'qty_demand': qty_to_keep,
                })
                transfer_line.update_qty_pending_done_invoiced()

            line.order_id.message_post(body=_(
                "Se canceló el saldo pendiente de la línea '%s'. "
                "Cantidad anterior: %s. Nueva cantidad: %s. Cantidad cancelada: %s."
            ) % (
                line.name,
                qty_current,
                qty_to_keep,
                qty_to_cancel,
            ))

        return True
    
    def _cancel_not_sent_wms_task_qty(self, qty_to_cancel):
        self.ensure_one()

        remaining_qty = qty_to_cancel
        task_lines = self.env['wms.task.line'].search([
            ('sale_line_id', '=', self.id),
            ('task_id.state_preparation', 'not in', ['undone', 'cancel']),
            ('task_digip_state', '=', 'no'),
        ], order='id desc')

        for task_line in task_lines:
            if remaining_qty <= 0:
                break

            task = task_line.task_id
            line_qty = task_line.quantity or 0

            if line_qty <= 0:
                continue

            if task_line.quantity_picked or task_line.quantity_controlled:
                raise ValidationError(_(
                    "No se puede cancelar la tarea '%s' porque ya tiene cantidad "
                    "preparada o controlada."
                ) % task.name)

            if line_qty <= remaining_qty:
                remaining_qty -= line_qty
                task_line.unlink()
            else:
                task_line.write({
                    'quantity': line_qty - remaining_qty,
                })
                remaining_qty = 0

            if task and not task.task_line_ids:
                task.write({
                    'state_preparation': 'cancel',
                })

        return True
    
    def action_reactivate_line(self):
        for line in self:
            if line.display_type:
                continue

            if line.wms_line_state == 'active':
                continue

            qty_restore = line.wms_qty_antigued or 0

            if not qty_restore:
                raise ValidationError(_(
                    "No se puede activar la línea porque no tiene cantidad anterior guardada."
                ))

            line.with_context(skip_wms_update=True).write({
                'wms_line_state': 'active',
                'product_uom_qty': qty_restore,
            })

            line.update_wms_transfer_line()
            line.update_stock_erp()

            line.order_id.message_post(body=_(
                "La línea de pedido '%s' fue marcada como Activa. "
                "Cantidad restaurada: %s."
            ) % (
                line.name,
                qty_restore,
            ))

        return True