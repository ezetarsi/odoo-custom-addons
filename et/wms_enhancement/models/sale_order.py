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
    
    wms_qty_delivered = fields.Float(string="Cantidad Entregada", copy=False)
    wms_qty_invoiced = fields.Float(string="Cantidad Facturada", copy=False)
    wms_qty_antigued = fields.Float(string="Cantidad Anterior", copy=False)
    wms_line_state = fields.Selection([
            ('inactive', 'Inactivo'),
            ('active', 'Activo')
        ],
        string="Estado Línea venta", 
        default='active', copy=False, 
        index=True
    )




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
            if line.wms_line_state == 'inactive':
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

    def _check_line_can_be_inactivated(self):
        for line in self:
            if line.wms_line_state == 'inactive':
                raise ValidationError(_("La línea ya está inactiva."))

            if line.invoice_lines:
                raise ValidationError(_("No puede inactivar la línea porque ya fue facturada."))

            delivered_moves = line.move_ids.filtered(lambda move: move.state == 'done')
            if delivered_moves:
                raise ValidationError(_("No puede inactivar la línea porque ya fue entregada."))

            task_lines = self.env['wms.task.line'].search([
                ('sale_line_id', '=', line.id),
                ('task_id.state_preparation', 'not in', ['undone', 'cancel']),
            ])

            if task_lines:
                sent_task_lines = task_lines.filtered(lambda t: t.task_digip_state != 'no')
                if sent_task_lines:
                    task_names = ', '.join(sent_task_lines.mapped('task_id.name'))

                    raise ValidationError(_(
                        "No puede inactivar la línea porque tiene tareas enviadas "
                        "a DIGIP: %s."
                    ) % task_names)

                task_names = ', '.join(task_lines.mapped('task_id.name'))

                raise ValidationError(_(
                    "No puede inactivar la línea porque tiene tareas WMS asociadas: %s.\n\n"
                    "Primero debe deshacer o cancelar la tarea."
                ) % task_names)

    def action_inactivate_line(self):
        for line in self:
            if line.display_type:
                continue

            line._check_line_can_be_inactivated()

            pending_moves = line.move_ids.filtered(
                lambda move: move.state not in ('done', 'cancel')
            )

            if pending_moves:
                pending_moves._action_cancel() 

            wms_qty_antigued = line.product_uom_qty
            line.with_context(skip_wms_update=True).write({
                'wms_qty_antigued': wms_qty_antigued,
                'wms_line_state': 'inactive',
                'product_uom_qty': 0,
                'product_packaging_qty': 0,
            })

            line.order_id.message_post(body=_(
                "La línea de pedido '%s' fue marcada como Inactiva."
            ) % line.name)

        return True

    def action_reactivate_line(self):
        for line in self:
            if line.display_type:
                continue

            if line.wms_line_state == 'active':
                continue

            line.with_context(skip_wms_update=True).write({'wms_line_state': 'active'})
            line.order_id.message_post(body=_(
                "La línea de pedido '%s' fue marcada como Activa."
            ) % line.name)
        return True
    
    def action_cancel_remaining_qty(self):
        for line in self:
            if line.display_type:
                continue

            transfer = line.order_id.transfer_id
            if not transfer:
                continue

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

            qty_sent_digip = sum(sent_task_lines.mapped('quantity'))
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

            if qty_to_keep <= 0:
                line.action_inactivate_line()
                continue

            if line.product_uom_qty <= qty_to_keep:
                raise ValidationError(_(
                    "No hay saldo pendiente para cancelar.\n\n"
                    "Cantidad actual: %s\n"
                    "Cantidad mínima a conservar: %s"
                ) % (
                    line.product_uom_qty,
                    qty_to_keep,
                ))

            qty_to_cancel = line.product_uom_qty - qty_to_keep
            # Cancelar tareas WMS no enviadas
            line._cancel_not_sent_wms_task_qty(qty_to_cancel)
            # Reducir la línea de venta hasta lo facturado/entregado/enviado
            line.with_context(skip_wms_update=True).write({
                'product_uom_qty': qty_to_keep,
                'wms_line_state': 'active',
            })

            if transfer_line:
                transfer_line.write({
                    'qty_demand': qty_to_keep,
                    'qty_pending': max(transfer_line.qty_pending - qty_to_cancel, 0),
                })
                transfer_line.update_qty_pending_done_invoiced()

            line.order_id.message_post(body=_(
                "Se canceló el saldo pendiente de la línea '%s'. "
                "Cantidad anterior: %s. Nueva cantidad: %s."
            ) % (
                line.name,
                line.product_uom_qty + qty_to_cancel,
                qty_to_keep,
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

            if line_qty <= remaining_qty:
                remaining_qty -= line_qty
                task_line.unlink()
            else:
                task_line.write({'quantity': line_qty - remaining_qty})
                remaining_qty = 0

            if task and not task.task_line_ids:
                task.write({'state_preparation': 'cancel'})

        if remaining_qty > 0:
            # No pasa nada grave si no había tareas por todo el saldo.
            # El resto se descuenta de qty_pending en transfer_line.
            return True
        return True