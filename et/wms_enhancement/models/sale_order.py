from odoo import models, fields, api, _
from odoo.exceptions import UserError, ValidationError
from collections import defaultdict
from odoo.tools.float_utils import float_compare
from time import perf_counter
from datetime import timedelta
import math
import logging
_logger = logging.getLogger(__name__)


class SaleOrderInherit(models.Model):
    _inherit = 'sale.order'


    transfer_id = fields.Many2one(string="Transferencia", comodel_name="wms.transfer", copy=False)
    preselection_id = fields.Many2one(string="Preselección", comodel_name="wms.preselection", copy=False)
    is_fraction = fields.Boolean(string="Es Fraccionado?", default=False, compute="_compute_is_fraction", copy=False)
    is_invoice_advanced = fields.Boolean(string="Factura adelantada", default=False, copy=False)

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
                
    def action_open_sale_order_cancel_pending_wizard(self):
        self.ensure_one()
        wizard = self.env['sale.order.cancel.pending.wizard'].create({
            'partner_id': self.partner_id.id,
            'sale_order_ids': [(6, 0, [self.id])],
        })
        return {
            'name': _('Cancelar Pedidos de Venta Pendientes'),
            'type': 'ir.actions.act_window',
            'res_model': 'sale.order.cancel.pending.wizard',
            'view_mode': 'form',
            'res_id': wizard.id,
            'target': 'new',
        }
            
    def action_create_invoice_advanced(self):
        self.ensure_one()
        validate = False
        if self.state == 'draft':
            self.action_confirm()
            validate = True

        if not validate:
            if self.transfer_id.all_task_ids.filtered(lambda t: t.state_preparation not in ['undone', 'cancel']):
                raise ValidationError(_("No se puede generar la factura adelantada porque ya hay tareas en preparación o completadas."))

        #VALIDACIONES
        invoice_user_id = self.user_id
        tipo = self.condicion_m2m.name if self.condicion_m2m else 'TIPO 1'
        proportion_blanco, proportion_negro = {
            'TIPO 1': (1.0, 0.0),
            'TIPO 2': (0.5, 0.5),
            'TIPO 3': (0.0, 1.0),
            'TIPO 4': (0.25, 0.75),
        }.get(tipo, (1.0, 0.0))

        company_blanca = self.company_id
        company_negra = self.env['res.company'].browse(1)

        invoice_lines_blanco = []
        invoice_lines_negro = []
        sequence = 1
        order_line = self.order_line.filtered(lambda l: l.product_id and l.is_compromised)
        for line in order_line:
            if not line:
                continue

            if line.product_uom_qty <= 0:
                continue

            base_vals = line._prepare_invoice_line(sequence=sequence)
            qty_total = line.product_uom_qty
            qty_blanco = int(math.floor(qty_total * proportion_blanco))
            qty_negro = qty_total - qty_blanco

            if qty_blanco > 0:
                blanco_vals = base_vals.copy()
                blanco_vals['quantity'] = qty_blanco
                blanco_vals['company_id'] = company_blanca.id
                taxes = line.tax_id
                blanco_vals['tax_ids'] = [(6, 0, taxes.ids)] if taxes else False
                invoice_lines_blanco.append((0, 0, blanco_vals))

            if qty_negro > 0:
                negro_vals = base_vals.copy()
                negro_vals['quantity'] = qty_negro
                negro_vals['company_id'] = company_negra.id
                if tipo != 'TIPO 3':
                    negro_vals['price_unit'] = negro_vals.get('price_unit', 0.0) * 1.21
        
                negro_vals['tax_ids'] = False
                invoice_lines_negro.append((0, 0, negro_vals))
            sequence += 1
        invoices = self.env['account.move']

        # Crear factura blanca
        if invoice_lines_blanco:            
            vals_blanco = self._prepare_invoice_base_vals(company_blanca)
            vals_blanco['invoice_line_ids'] = invoice_lines_blanco
            vals_blanco['invoice_user_id'] = invoice_user_id
            vals_blanco['partner_bank_id'] = False            
            vals_blanco['company_id'] = company_blanca.id

            if not vals_blanco.get('journal_id'):
                journal = self.env['account.journal'].search([
                    ('type', '=', 'sale'),
                    ('company_id', '=', company_blanca.id),                    
                    ('code', '=', '00010')
                ], limit=1)
                if not journal:
                    raise UserError(f"No se encontr\u00f3 un diario de ventas para la compa\u00f1\u00eda {self.company_id.name}.")
                vals_blanco['journal_id'] = journal.id
            invoices += self.env['account.move'].with_company(company_blanca).create(vals_blanco)

        # Crear factura negra
        if invoice_lines_negro:
            vals_negro = self._prepare_invoice_base_vals(company_negra)
            vals_negro['invoice_line_ids'] = invoice_lines_negro
            vals_negro['invoice_user_id'] = invoice_user_id                        
            vals_negro['company_id'] = company_negra.id
            # Asignar journal correcto
            journal = self.env['account.journal'].search([
                ('type', '=', 'sale'),
                ('company_id', '=', company_negra.id)
            ], limit=1)
            if not journal:
                raise UserError("No se encontró un diario de ventas para Producción B.")
            vals_negro['journal_id'] = journal.id
            vals_negro['partner_bank_id'] = False
            invoices += self.env['account.move'].with_company(company_negra).create(vals_negro)

        if not invoice_lines_blanco and not invoice_lines_negro:
            raise UserError("No se pudieron crear las facturas. Verifique que debe tener líneas de tarea válidas.")
        
        # Relacionar con la transferencia
        invoices.write({'invoice_origin': self.name})
        order_line._recompute_wms_qtys_from_tasks()
        self.write({'is_invoice_advanced': True})
        self.transfer_id.write({'is_invoice_advanced': True})

        if len(invoices) == 1:
            return {
                'name': "Factura generada",
                'type': 'ir.actions.act_window',
                'res_model': 'account.move',
                'view_mode': 'form',
                'res_id': invoices[0].id,
            }
        else:
            return {
                'name': "Facturas generadas",
                'type': 'ir.actions.act_window',
                'res_model': 'account.move',
                'view_mode': 'tree,form',
                'domain': [('id', 'in', invoices.ids)],
            }

    def set_due_date_plus_x(self, x):
        today = fields.Date.context_today(self)
        new_date = today + timedelta(days=x)
        return new_date
    
    def _prepare_invoice_base_vals(self, company):
        invoice_date_due = fields.Date.context_today(self)
        #MERGE 
        payment_term_id = self.payment_term_id
        pricelist_id = self.pricelist_id
        special_price = self.special_price
        partner_invoice_id = self.partner_invoice_id
        fiscal_position_id = self.fiscal_position_id.id if self.fiscal_position_id else False

        if payment_term_id:
            extra_days = max(payment_term_id.line_ids.mapped('days') or [0])
            invoice_date_due = self.set_due_date_plus_x(extra_days)
        
        return {
            'move_type': 'out_invoice',
            'partner_id': partner_invoice_id.id,
            'partner_shipping_id': self.partner_shipping_id.id,
            'invoice_date': fields.Date.context_today(self),
            'invoice_date_due': invoice_date_due,
            'company_id': self.company_id.id,
            'currency_id': self.company_id.currency_id.id,
            'invoice_origin': self.name,
            'payment_reference': self.name,
            'fiscal_position_id': fiscal_position_id,
            'invoice_payment_term_id': payment_term_id.id,
            'wms_code': self.name,
            'pricelist_id': pricelist_id.id,
            'special_price': special_price,
            'transfer_id': self.transfer_id.id if self.transfer_id else False,
            'narration': self.note,
        }
        
    def action_update_wms_delivered_invoiced(self):
        for record in self:
            record.order_line._recompute_wms_qtys_from_tasks()
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Cantidades WMS'),
                'message': _('Se recalcularon las cantidades entregadas y facturadas.'),
                'type': 'success',
                'sticky': False,
            }
        }

                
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


    def _action_launch_stock_rule(self, previous_product_uom_qty=False):
        return
    
    @api.model
    def create(self, vals):
        line = super().create(vals)
        line.update_wms_transfer_line()
        return line

    def _get_reserve_stock_move(self):
        """Movimiento de reserva de esta línea de venta."""
        self.ensure_one()
        return self.env['stock.moves.erp'].search([
            ('sale_line_id', '=', self.id),
            ('type', '=', 'reserve'),
        ], limit=1)

    def _check_product_change_allowed(self):
        """
        Con tareas generadas el cambio de producto no se puede propagar: la
        línea de tarea no admite cambiar el producto, y lo que ya salió a Digip
        salió con el producto viejo.
        """
        self.ensure_one()
        task_lines = self.env['wms.task.line'].search([
            ('sale_line_id', '=', self.id),
            ('task_id.state_preparation', 'not in', ('cancel', 'undone')),
        ])
        if not task_lines:
            return

        task_names = ', '.join(sorted(set(task_lines.mapped('task_id.name'))))
        raise UserError(_(
            "No se puede cambiar el producto de la línea porque ya tiene tareas "
            "generadas: %(tasks)s.\n\n"
            "Cancelá la línea y agregá una nueva con el producto correcto."
        ) % {'tasks': task_names})

    def _apply_product_change(self, old_product):
        """
        Mueve el compromiso del producto viejo al nuevo y reapunta la
        transferencia. Corre después del write, con el producto ya cambiado.
        """
        self.ensure_one()

        move = self._get_reserve_stock_move()
        if move and move.product_id != self.product_id:
            stock_erp = self.env['stock.erp'].search([
                ('product_id', '=', self.product_id.id)
            ], limit=1)
            if not stock_erp:
                raise UserError(_(
                    "No existe stock ERP para [%(code)s] %(prod)s, no se puede "
                    "comprometer el producto nuevo."
                ) % {
                    'code': self.product_id.default_code or '',
                    'prod': self.product_id.display_name,
                })

            #Devuelve el comprometido al producto viejo. Eso además deja la línea
            #de transferencia en qty_demand 0 e is_available False.
            move.unreserve_stock()
            move.write({
                'stock_erp': stock_erp.id,
                'product_id': self.product_id.id,
                'quantity': self.product_uom_qty,
                'quantity_compromising': self.product_uom_qty,
                'uxb': self.product_packaging_id.qty or 0,
            })

            #Si el producto nuevo tiene stock se compromete y la transferencia
            #vuelve a quedar disponible. Si no alcanza, el cambio NO se corta:
            #queda sin comprometer y la línea no disponible, igual que hace
            #ventas cuando se pide más de lo que hay.
            committed = move.quantity_compromising <= stock_erp.disponible_unidades
            if committed:
                move.compromised_stock()

            #is_compromised lo sincroniza el write de stock.moves.erp.
            self.with_context(skip_wms_update=True).write({
                'is_available': committed,
            })

        transfer = self.order_id.transfer_id
        if transfer:
            transfer_line = self.env['wms.transfer.line'].search([
                ('sale_line_id', '=', self.id),
                ('transfer_id', '=', transfer.id),
                ('transfer_id.state', '!=', 'cancel'),
            ], limit=1)
            if transfer_line and transfer_line.product_id != self.product_id:
                transfer_line.write({
                    'product_id': self.product_id.id,
                    'lot_name': False,
                })
                transfer_line.update_availability_sql()
                transfer_line.update_qty_pending_done_invoiced()

        if self.is_available:
            detalle = _("Se comprometió el stock del producto nuevo.")
        else:
            detalle = _(
                "El producto nuevo no tiene stock disponible: la línea quedó "
                "sin comprometer y fuera de la transferencia."
            )

        self.order_id.message_post(body=_(
            "Se cambió el producto de una línea: [%(old_code)s] %(old)s "
            "→ [%(new_code)s] %(new)s. %(detalle)s"
        ) % {
            'old_code': old_product.default_code or '',
            'old': old_product.display_name,
            'new_code': self.product_id.default_code or '',
            'new': self.product_id.display_name,
            'detalle': detalle,
        })

    def write(self, vals):
        if self.env.context.get('skip_wms_update'):
            return super().write(vals)

        #El cambio de producto se valida ANTES de escribir: si hay tareas no se
        #puede propagar y conviene cortar sin haber tocado nada.
        old_products = {}
        if 'product_id' in vals:
            for line in self:
                if line.product_id.id == vals['product_id']:
                    continue
                line._check_product_change_allowed()
                old_products[line.id] = line.product_id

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

        #Se propaga primero el producto: deja el movimiento y la línea de
        #transferencia apuntando al nuevo antes de recalcular cantidades.
        for line in self:
            old_product = old_products.get(line.id)
            if old_product:
                line._apply_product_change(old_product)

        if check_wms:
            lines_to_update = self.env['sale.order.line']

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

            transfer_line = False
            if line.order_id.transfer_id:
                transfer_line = self.env['wms.transfer.line'].search([
                    ('sale_line_id', '=', line.id),
                    ('transfer_id', '=', line.order_id.transfer_id.id),
                    ('transfer_id.state', '!=', 'cancel'),
                ], limit=1)

            active_task_lines = self.env['wms.task.line'].search([('sale_line_id', '=', line.id),
                                                                ('task_id.state_preparation', 'not in', ['undone', 'cancel'])])

            complet_task_lines = active_task_lines.filtered(lambda t: t.task_digip_state in ['remitido', 'received', 'completed'])
            sent_task_lines = active_task_lines.filtered(lambda t: t.task_digip_state in ['sent', 'pending', 'preparation'])
            not_sent_task_lines = active_task_lines.filtered(lambda t: t.task_digip_state == 'no')

            qty_sent_task = sum(sent_task_lines.mapped('quantity')) #ejemplo si no hay nada enviado, qty_sent_task = 0
            qty_complet_task = sum(complet_task_lines.mapped('quantity_picked'))
            qty_not_sent_task = sum(not_sent_task_lines.mapped('quantity'))
            qty_task = qty_sent_task + qty_complet_task + qty_not_sent_task
            qty_task_sent_complet = qty_sent_task + qty_complet_task
            old_qty = line.product_uom_qty
            new_product_uom_qty = qty_task_sent_complet
            qty_canceled = old_qty - new_product_uom_qty
            if line.product_uom_qty == qty_task_sent_complet:
                raise ValidationError(_("No hay cantidad pendiente para cancelar en la línea '%s'." % line.name))

            # Cancela o elimina tareas no enviadas a DIGIP
            if not not_sent_task_lines:
                line._cancel_not_sent_wms_task_qty(not_sent_task_lines)
            
            # CASO 1: no hay nada firme, se cancela toda la línea
            if qty_task <= 0:
                #quitar el stock comprometido
                stock_moves_erp = self.env['stock.moves.erp'].search([('sale_line_id', '=', line.id)], limit=1)
                if stock_moves_erp:
                    line.update_stock_moves_erp_cancel(stock_moves_erp)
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
                line.with_context(skip_wms_update=True).write({
                    'wms_qty_antigued': old_qty,
                    'wms_line_state': 'cancel',
                    'product_uom_qty': 0,
                    'product_packaging_qty': 0,
                })
                line.order_id.message_post(body=_(
                    "La línea de pedido '%s' fue cancelada completamente. "
                    "Cantidad anterior: %s."
                ) % (line.name, old_qty))
                stock_erp = self.env['stock.erp'].search([('product_id', '=', line.product_id.id)], limit=1)
                if stock_erp:
                    stock_erp.corregir_comprometido_total()
                continue

            # CASO 2: hay parte entregada, se conserva esa cantidad
            line.with_context(skip_wms_update=True).write({
                'product_uom_qty': new_product_uom_qty,
            })
            stock_erp = self.env['stock.erp'].search([('product_id', '=', line.product_id.id)], limit=1)
            if stock_erp:
                stock_erp.corregir_comprometido_total()
            # Actualizar el stock por la reducción de cantidad
            line.update_stock_erp_from_cancel(new_product_uom_qty)
            if transfer_line:
                transfer_line.write({'qty_demand': new_product_uom_qty})
                transfer_line.update_qty_pending_done_invoiced()

            line.order_id.message_post(body=_(
                "Se canceló el saldo pendiente de la línea '%s'. "
                "Cantidad anterior: %s. Nueva cantidad: %s. Cantidad cancelada: %s."
            ) % (line.name, old_qty, new_product_uom_qty, qty_canceled))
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

            if task and len(task.task_line_ids) == 0: #ejemplo: si la tarea queda sin líneas, se cancela
                task.write({
                    'state_preparation': 'cancel',
                })
                task.message_post(body=_("La tarea '%s' fue cancelada automáticamente porque la línea de pedido asociada fue cancelada.") % task.name)
        return True
    
    def _recompute_wms_qtys_from_tasks(self):
        """
            Recalcula:
            - wms_qty_delivered desde las líneas de tareas WMS.
            - wms_qty_invoiced desde las facturas de cliente vinculadas
            a la línea de venta.
        """
        if not self:
            return True

        TaskLine = self.env['wms.task.line']
        done_states = ('received', 'remitido', 'completed')
        inactive_states = ('cancel', 'undone')
        delivered_by_line = dict.fromkeys(self.ids, 0.0)
        # ---------------------------------------------------------
        # ENTREGADO: depende de las tareas WMS
        # ---------------------------------------------------------
        delivered_data = TaskLine.read_group(
            domain=[
                ('sale_line_id', 'in', self.ids),
                ('task_id.state_preparation', 'not in', inactive_states),
                ('task_id.digip_state', 'in', done_states),
            ],
            fields=[
                'sale_line_id',
                'quantity_picked:sum',
            ],
            groupby=['sale_line_id'],
            lazy=False,
        )

        for row in delivered_data:
            group = row.get('sale_line_id')
            if group:
                delivered_by_line[group[0]] = row.get('quantity_picked') or 0.0

        precision = self.env['decimal.precision'].precision_get('Product Unit of Measure')
        batches = defaultdict(list)
        for line in self:
            delivered = delivered_by_line.get(line.id, 0.0)
            invoiced = line.qty_invoiced or 0.0
            # Si ya está igual, no escribimos nada.
            if (float_compare(line.wms_qty_delivered, delivered, precision_digits=precision) == 0
                    and float_compare(line.wms_qty_invoiced, invoiced, precision_digits=precision) == 0):
                continue

            batches[(delivered, invoiced)].append(line.id)
        # ---------------------------------------------------------
        # ACTUALIZACIÓN
        # ---------------------------------------------------------
        for (delivered, invoiced), ids in batches.items():
            self.browse(ids).write({
                'wms_qty_delivered': delivered,
                'wms_qty_invoiced': invoiced,
            })
        return True
    
    def update_stock_moves_erp_cancel(self, stock_moves_erp):
        """
            Actualiza los movimientos de stock ERP asociados a la línea de venta
            cuando se cancela la línea.
        """
        stock_moves_erp.write({
            'quantity_compromising': 0.0,
            'quantity': 0.0,
            'state': 'cancel',
        })
        return True