from datetime import timedelta
from io import BytesIO
from tkinter import Canvas
from odoo import models, fields, api, _
from odoo.exceptions import UserError, ValidationError
from requests.structures import CaseInsensitiveDict
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from urllib.parse import quote
import base64
import requests
import math
import logging
_logger = logging.getLogger(__name__)


class WMSTask(models.Model):
    _name = 'wms.task'
    _inherit=['mail.thread', 'mail.activity.mixin']

    name = fields.Char()    
    state_preparation = fields.Selection(string="Estado", selection=[
        ('no', 'No aplica'),
        ('pending', 'Pendiente'),
        ('preparation', 'En Preparación'),
        ('control', 'Control'),
        ('delivery', 'Entregado'),
        ('received', 'Recibido'),
        ('undone', 'Deshecho'),
        ('cancel', 'Cancelado'),
    ], default='pending', tracking=True)
    type = fields.Selection(string="Tipo", selection=[
        ('purchase_china', 'Compra China'),
        ('reception', 'Recepción'),
        ('preparation', 'Preparación'),
        ('return', 'Devolución'),
        ('undo', 'Desarmar'),
        ('fraction', 'Fraccionado'),
        ('replenish', 'Reposición'),
        ('relocate', 'Reubicación')
    ], tracking=True)
    invoicing_type = fields.Char(string="Tipo de Facturación", tracking=True)
    invoice_ids = fields.One2many(string="Facturas", comodel_name="account.move", inverse_name="task_id")
    invoice_count = fields.Integer(string="Facturas", compute="_compute_invoice_count")
    invoice_state = fields.Selection(string="Estado de Facturación", selection=[
        ('no', 'No Facturado'),
        ('invoiced', 'Facturado')
    ], default='no', tracking=True)
    priority = fields.Integer(string="Prioridad", tracking=True)
    assigned_user_id = fields.Many2one(string="Asignado a", comodel_name="res.users", tracking=True)
    task_line_ids = fields.One2many(string="Líneas de Tarea", comodel_name="wms.task.line", inverse_name="task_id")
    transfer_id = fields.Many2one(string="Transferencia", comodel_name="wms.transfer", tracking=True)
    transfer_ids = fields.Many2many(string="Transferencias Mergeadas", comodel_name="wms.transfer", tracking=True)
    partner_id = fields.Many2one(string="Contacto", comodel_name="res.partner", tracking=True)
    partner_address_id = fields.Many2one(string="Dirección de Entrega", comodel_name="res.partner", tracking=True)
    origin = fields.Char(string="Documento", tracking=True)
    company_id = fields.Many2one(string="Compañía", comodel_name="res.company", tracking=True)
    digip_state = fields.Selection(string="Digip", selection=[
        ('no', 'No enviado'),
        ('sent', 'Enviado'),
        ('pending', 'Pendiente'),
        ('preparation', 'En Preparación'),
        ('completed', 'Completo'),
        ('received', 'Recibido'),
        ('remitido', 'Remitido')
    ], default='no', tracking=True)

    ## recepcion
    container = fields.Char(string="Contenedor", tracking=True)
    dispatch = fields.Char(string="N° Despacho", tracking=True)
    license = fields.Char(string="Licencia", tracking=True)

    # preparation
    pending_task_line_ids = fields.One2many(string="Pendiente", comodel_name="wms.task.line", compute="_compute_pending_task_lines")
    declared_value = fields.Float(string="Valor Declarado", default=0, tracking=True)
    #next_location_id = fields.Many2one(string="Siguiente Ubicación", comodel_name="wms.stock.location", compute="_compute_next_location")
    stock_move_erp = fields.Many2one(comodel_name="wms.task", string="Movimiento de Stock ERP", tracking=True)

    ## statistics
    percent_complete = fields.Float(string="Completado %", compute="_compute_percent_complete", tracking=True, store=True)
    bultos_count = fields.Float(string="Bultos", compute="_compute_bultos_count", tracking=True, store=True)
    bultos_prepared = fields.Float(string="Bultos Preparados", compute="_compute_bultos_prepared", tracking=True, store=True)
    packages_count = fields.Float(string="Paquetes", tracking=True, store=True)

    # scheduled_at = fields.Datetime()
    date_start = fields.Datetime(string="Inicio", tracking=True)
    date_done = fields.Datetime(string="Fin", tracking=True)
    preparation_time = fields.Datetime(string="Tiempo de Preparación", tracking=True)
    shared_route = fields.Selection([('no', 'No Enviado HDR'), ('si', 'Enviado HDR')], default='no', string='Ruteo HDR', copy=False, tracking=True)
    
    # transporte
    carrier_id = fields.Many2one(string="Transporte", related='partner_address_id.property_delivery_carrier_id', store=True, tracking=True)
    tms_stock_picking_id = fields.Many2one("tms.stock.picking", string="Ruteo TMS", ondelete="set null", index=True, tracking=True)
    is_merge = fields.Boolean(string="¿Es Tarea Merge?", default=False, tracking=True)
    stock_consumed = fields.Boolean(string="Stock Consumido", default=False, tracking=True)

    product_ids = fields.Many2many(
        comodel_name='product.product',
        string='Productos',
        compute='_compute_product_ids',
        store=True    
    )
    
    # ETIQUETA
    partner_tag_ids = fields.Many2many(
        comodel_name="res.partner.category",
        string="Etiquetas",
        related="partner_id.category_id",
        relation="wms_task_partner_category_rel",
        column1="task_id",
        column2="category_id",
        store=True,
        readonly=True,
    )
    
    category_producto_ids = fields.Many2many(
        'product.category',
        string='Categorías Productos',
        compute='_compute_category_producto_ids',
        store=True
    )
    
    #CLIENTE BLOQUEADO
    is_debtor = fields.Boolean(string="Deudor", store=True)
    is_not_receive = fields.Boolean(string="No Recibe", store=True)
    is_priority = fields.Boolean(string="Prioritario", store=True)
    is_invoice_advanced = fields.Boolean(string="Factura Adelantada", store=True, default=False)
    #COMPRAS
    stock_purchase_received = fields.Boolean(string="Stock Insumos Ingresado", default=False, tracking=True)
    operation_type = fields.Selection(string="Tipo de Operación", related="transfer_id.operation_type", store=True, tracking=True)
    purchase_remito = fields.Char(string="Nro. Remito", store=True, tracking=True)
    
    
    @api.model
    def create(self, vals):
        if vals.get('name', 'New') in (False, 'New', '/'):
            vals['name'] = self.env['ir.sequence'].next_by_code('wms.task') or 'New'

        transfer_id = vals.get('transfer_id')
        if transfer_id and 'origin' in self._fields and not vals.get('origin'):
            transfer = self.env['wms.transfer'].browse(transfer_id)
            if transfer.exists():
                vals['origin'] = transfer.origin

        total_bultos = 0
        task_line_ids = vals.get('task_line_ids')
        if task_line_ids:
            for line in task_line_ids:
                line_bultos = line.quantity / line.transfer_line_id.uxb
                total_bultos += line_bultos

        vals['bultos_count'] = total_bultos
        wms_partner_blocked = self.env['wms.partner.blocked'].search(['|', ('partner_id', '=', vals.get('partner_id')), 
                                                                    ('partner_id', '=', vals.get('partner_address_id'))], limit=1)
        if wms_partner_blocked:
            vals['is_debtor'] = wms_partner_blocked.is_debtor
            vals['is_not_receive'] = wms_partner_blocked.is_not_receive
            vals['is_priority'] = wms_partner_blocked.is_priority
        else:
            vals['is_debtor'] = False
            vals['is_not_receive'] = False
            vals['is_priority'] = False
        res = super().create(vals)
        for record in res:
            if record.type == 'preparation':
                record.update_stock_move_erp_digip()
        return res
    
    def _recompute_enviado_digip(self):
        """Devuelve o descuenta 'Enviado a Digip' según en qué estado quedó la tarea."""
        products = self.mapped('task_line_ids.product_id')
        if products:
            self.env['stock.erp'].recompute_enviado_digip_by_products(products)

    def _cleanup_stock_move_task_links(self):
        """
        Desvincula del movimiento las tareas canceladas o deshechas.
        No sirven para nada y solo ensucian el campo Tareas.
        """
        dead = self.filtered(lambda t: t.state_preparation in ('cancel', 'undone'))
        if not dead:
            return

        moves = self.env['stock.moves.erp'].search([('task_ids', 'in', dead.ids)])
        if moves:
            moves.write({'task_ids': [(3, task.id) for task in dead]})

    def _sync_stock_after_state_change(self):
        self._recompute_enviado_digip()
        self._cleanup_stock_move_task_links()

    def write(self, vals):
        #Cualquier cambio de estado puede sumar o devolver unidades enviadas.
        recompute_digip = 'digip_state' in vals or 'state_preparation' in vals

        if 'partner_id' not in vals and 'partner_address_id' not in vals:
            res = super(WMSTask, self).write(vals)
            if recompute_digip:
                self._sync_stock_after_state_change()
            return res

        for record in self:
            record_vals = dict(vals)
            partner_id = record_vals.get('partner_id', record.partner_id.id or False)
            partner_address_id = record_vals.get('partner_address_id', record.partner_address_id.id or False)
            partner_ids = [
                partner
                for partner in (partner_id, partner_address_id)
                if partner
            ]
            wms_partner_blocked = self.env['wms.partner.blocked'].search([('partner_id', 'in', partner_ids)], limit=1)
            record_vals.update({
                'is_debtor': wms_partner_blocked.is_debtor if wms_partner_blocked else False,
                'is_not_receive': wms_partner_blocked.is_not_receive if wms_partner_blocked else False,
                'is_priority': wms_partner_blocked.is_priority if wms_partner_blocked else False,
            })
            super(WMSTask, record).write(record_vals)

        if recompute_digip:
            self._sync_stock_after_state_change()
        return True
        
    
    #--------------------------------------------------
    #
    #                    COMPUTADOS
    #
    #--------------------------------------------------

    @api.depends('task_line_ids.quantity', 'task_line_ids.uxb')
    def _compute_bultos_count(self):
        for record in self:
            total_bultos = 0
            for line in record.task_line_ids:
                if line.quantity > 0 and line.uxb and line.bultos > 0:
                    total_bultos += line.bultos
            record.bultos_count = total_bultos
            
    @api.depends('task_line_ids.quantity_picked', 'task_line_ids.uxb', 'digip_state')
    def _compute_bultos_prepared(self):
        for record in self:
            total_bultos = 0
            if record.type in ('preparation', 'return') and record.digip_state in ('received', 'remitido', 'completed'):
                for line in record.task_line_ids:
                    if line.quantity_picked > 0 and line.uxb > 0:
                        line_bultos = line.quantity_picked / line.uxb
                        total_bultos += line_bultos
            record.bultos_prepared = total_bultos
            
    @api.depends('bultos_count', 'bultos_prepared')
    def _compute_percent_complete(self):
        for record in self:
            if record.bultos_count > 0 and record.bultos_prepared > 0:
                percent_complete = (record.bultos_prepared / record.bultos_count) * 100
                record.percent_complete = max(0.0, min(100.0, percent_complete))
            else:
                record.percent_complete = 0.0
    
    @api.depends('invoice_ids')
    def _compute_invoice_count(self):
        AccountMove = self.env['account.move']
        for task in self:
            task.invoice_count = AccountMove.search_count([
                ('move_type', '=', 'out_invoice'),
                ('state', '!=', 'cancel'),
                '|',
                ('task_id', '=', task.id),
                ('task_ids', 'in', task.id),
            ])

    @api.depends('task_line_ids.has_pending')
    def _compute_pending_task_lines(self):
        for record in self:            
            record.pending_task_line_ids = self.env['wms.task.line'].search([
                ('task_id', '=', record.id),
                ('has_pending', '=', True)
            ])

    @api.depends('task_line_ids.category_producto_id')
    def _compute_category_producto_ids(self):
        for record in self:
            record.category_producto_ids = record.task_line_ids.mapped('category_producto_id')

    @api.depends('task_line_ids.product_id')
    def _compute_product_ids(self):
        for task in self:
            task.product_ids = task.task_line_ids.mapped('product_id')
            task.category_producto_ids = task.task_line_ids.mapped('category_producto_id')
                   
    
    
    #--------------------------------------------------
    #
    #                      HELPERS
    #
    #--------------------------------------------------
    def _create_product_moves(self):
        for task in self:
            #agrupar las task_line_ids por producto_id y sumar la cantidad
            for line in task.task_line_ids:
                origin = line.transfer_line_id.transfer_id.origin
                product_id = line.product_id.id
                quantity = line.quantity_picked
                stock_erp = self.env['stock.erp'].search([('product_id', '=', product_id)], limit=1)
                if not stock_erp:
                    continue

                type = 'delivery'
                if line.transfer_line_id.transfer_id.operation_type == 'internal':
                    type = 'internal'
                elif line.transfer_line_id.transfer_id.operation_type in ['incoming', 'return']:
                    type = 'income'

                self.env['product.moves'].create({
                    'origin': origin,
                    'partner_id': line.task_id.partner_id.id if line.task_id.partner_id else False,
                    'sale_id': line.transfer_line_id.transfer_id.sale_id.id if line.transfer_line_id.transfer_id.sale_id else False,
                    'stock_erp_id': stock_erp.id,
                    'task_id': task.id,
                    'product_id': product_id,
                    'quantity': quantity,
                    'date': fields.Datetime.now(),
                    'type': type,
                    'reason': 'sale',
                })
    
    def _stract_note_sales(self):
        note = ""        
        #IS MERGE
        if not self.is_merge:
            if self.transfer_id.sale_id.note:
                note = self.transfer_id.sale_id.note
            else:
                note = self.name
        else:
            sale = self.transfer_ids.mapped('sale_id')
            note_list = [note for note in sale.mapped('note') if note]
            if note_list:
                note_list = [note.replace('<p>', '').replace('</p>', '').replace('<br>', '\n') for note in note_list]
                note = "\n".join(note_list)[:232]

        return note
    
    def _sync_sale_lines_wms_qtys(self):
        """
        Actualiza wms_qty_delivered y wms_qty_invoiced
        en las líneas de venta afectadas por esta tarea.
        """
        sale_lines = self.mapped('task_line_ids.sale_line_id').filtered(lambda l: l)

        if sale_lines:
            sale_lines._recompute_wms_qtys_from_tasks()

        return True

    def _sync_purchase_lines_wms_qtys(self):
        """
        Actualiza qty_received en las lineas de compra afectadas por esta tarea.
        """
        purchase_lines = self.mapped('task_line_ids.purchase_line_id').filtered(lambda l: l)

        if purchase_lines:
            purchase_lines._recompute_wms_qtys_from_tasks()

        return True
    
    def _fmt_dt_local(self, dt):
        """datetime -> string en zona del usuario."""
        if not dt:
            return ""
        dt_local = fields.Datetime.context_timestamp(self, dt)  # tz del usuario
        return dt_local.strftime('%d/%m/%Y')    

    def _prepare_remito_data(self, task, proportion, company_id, type):
        partner = task.partner_id
        partner_shipping = task.partner_address_id

        date = task.date_done
        date = date.strftime('%d-%m-%Y') if date else ''
        if partner.type == 'contact':
            partner_name = partner.name or ''
        else:
            partner_name = partner.parent_id.name or partner.name or ''

        partner_name = partner_name[:45]
        if type == 'b':
            partner_name = "%s*" % partner_name

        # Agrupado por producto + lote.
        lines = task._get_task_grouped_lines_for_logistic(
            use_picked=True,
            proportion=proportion,
            remito_type=type,
        )

        total_bultos = sum(line.get('bultos', 0.0) for line in lines)
        total_unidades = sum(line.get('unidades', 0.0) for line in lines)
        client_location = "%s, %s" % (
            partner_shipping.city or '',
            partner_shipping.state_id.name or '',
        )

        remito = {
            'date': date,
            'client': {
                'name': partner_name,
                'address': (partner_shipping.street or '')[:54],
                'location': client_location[:54],
                'cuit': partner.vat or '',
                'iva': partner.l10n_ar_afip_responsibility_type_id.name if partner.l10n_ar_afip_responsibility_type_id else '',
            },
            'origin': task._get_task_origin_text(),
            'task_name': task.name[:20] or '',
            'destination': {
                'name': "%s" % (partner_shipping.property_delivery_carrier_id.name or ''),
                'address': "%s" % (partner_shipping.property_delivery_carrier_id.address or ''),
            },
            'line_lines': lines,
            'total_bultos': task.packages_count,
            'total_units': task.bultos_prepared,
            'total_value': task.declared_value,
            'company_name': company_id.name,
        }

        return remito             

    def restore_digip_sent(self):
        """
        Devuelve al stock lo que esta tarea tenía enviado a Digip.
        Se recalcula desde las líneas de tarea en vez de restar, así no se
        descuenta de más si el envío ya se había anulado antes.
        """
        for record in self:
            record._recompute_enviado_digip()
    
    def decrease_sale_qty_delivered(self):
        for record in self:
            for line in record.task_line_ids:
                    line.sale_line_id.qty_delivered -= line.quantity_picked    
    
    def increase_sale_qty_delivered(self):
        for record in self:
            for line in record.task_line_ids:
                    line.sale_line_id.qty_delivered += line.quantity_picked

    def _get_task_transfers(self):
        self.ensure_one()
        if self.is_merge:
            return self.transfer_ids
        return self.transfer_id

    def _get_task_sales(self):
        self.ensure_one()

        if self.is_merge:
            sales = self.transfer_ids.mapped('sale_id')
        else:
            sales = self.transfer_id.sale_id if self.transfer_id else self.env['sale.order']

        return sales.filtered(lambda s: s)

    def _get_task_origin_text(self):
        self.ensure_one()

        transfers = self._get_task_transfers()
        origins = [origin for origin in transfers.mapped('origin') if origin]

        if origins:
            return ", ".join(origins)

        sales = self._get_task_sales()
        if sales:
            return ", ".join(sales.mapped('name'))

        return self.origin or self.name or ""

    def _get_task_transfer_ref_text(self):
        self.ensure_one()

        transfers = self._get_task_transfers()
        refs = [name for name in transfers.mapped('name') if name]

        if refs:
            return ", ".join(refs)

        return self.name or ""

    def _get_task_delivery_address_text(self):
        self.ensure_one()

        if self.carrier_id:
            if self.carrier_id.name == 'Reparto Propio':
                return "%s, %s, %s" % (
                    self.partner_address_id.street or '-',
                    self.partner_address_id.zip or '-',
                    self.partner_address_id.city or '-',
                )
            return self.carrier_id.address or ""

        return "%s, %s, %s" % (
            self.partner_address_id.street or '-',
            self.partner_address_id.zip or '-',
            self.partner_address_id.city or '-',
        )

    def _get_task_logistic_bultos(self):
        """
        Para hoja de ruta / compartido.

        Si ya fue recibido/remitido, uso paquetes reales de DigiP si existen.
        Si todavía no fue recibido, uso bultos demandados.
        """
        self.ensure_one()

        if self.digip_state in ('received', 'remitido', 'completed'):
            if self.packages_count:
                return self.packages_count
            return self.bultos_prepared or 0.0

        return self.bultos_count or 0.0

    def _get_task_logistic_line_count(self):
        """
        Para logística conviene contar productos únicos,
        no task_line_ids internas, porque en merge pueden repetirse por venta.
        """
        self.ensure_one()

        keys = set()

        for line in self.task_line_ids:
            code = (line.product_id.default_code or '').strip()
            lot = line.lot or ''
            if code:
                keys.add((code, lot))

        return len(keys)

    def _get_task_grouped_lines_for_logistic(self, use_picked=False, proportion=1.0, remito_type=False):
        """
        Agrupa líneas por producto + lote.

        use_picked=False:
            usa quantity demandada para envío/logística.

        use_picked=True:
            usa quantity_picked para remito.

        proportion:
            se usa para remito A/B según TIPO.

        remito_type:
            'a' => redondea hacia abajo
            'b' => redondea hacia arriba
        """
        self.ensure_one()

        grouped = {}

        for line in self.task_line_ids:
            if not line.product_id:
                continue

            base_qty = line.quantity_picked if use_picked else line.quantity
            base_qty = base_qty or 0

            if base_qty <= 0:
                continue

            qty = base_qty * proportion

            if remito_type and qty % 1 != 0:
                if remito_type == 'a':
                    qty = math.floor(qty)
                elif remito_type == 'b':
                    qty = math.ceil(qty)

            if qty <= 0:
                continue

            code = line.product_id.default_code or ''
            description = line.product_id.name or ''
            lot = line.lot or ''

            key = (code, description, lot)

            if key not in grouped:
                grouped[key] = {
                    'code': code,
                    'description': description[:55],
                    'nombre': ("[%s] %s" % (code, description))[:60],
                    'lote': lot,
                    'unidades': 0,
                    'bultos': 0.0,
                }

            grouped[key]['unidades'] += qty

            uxb = line.transfer_line_id.uxb if line.transfer_line_id else 0
            if uxb:
                grouped[key]['bultos'] += qty / float(uxb)
            else:
                grouped[key]['bultos'] += 1

        return list(grouped.values())
    
    def _apply_picked_qty_by_code(self, picked_by_code):
        """
        DigiP devuelve cantidades por código de producto.
        Odoo necesita guardar lo preparado por task_line_id,
        porque cada task_line_id tiene su sale_line_id y transfer_line_id.
        """
        self.ensure_one()
        TaskLine = self.env['wms.task.line']
        lines_by_code = {}
        for line in self.task_line_ids:
            code = (line.product_id.default_code or "").strip()
            if not code:
                continue

            lines_by_code.setdefault(code, TaskLine)
            lines_by_code[code] |= line

        affected_transfer_lines = self.env['wms.transfer.line']
        # Primero reseteamos picked/controlado.
        # Así, si DigiP no devuelve un producto, queda en 0 y no queda basura vieja.
        for line in self.task_line_ids:
            line.write({
                'quantity_picked': 0,
                'quantity_controlled': 0,
            })

        for code, qty_picked in picked_by_code.items():
            same_code_lines = lines_by_code.get(code, TaskLine)
            qty_picked = int(qty_picked or 0)
            same_code_lines = same_code_lines.sorted(
                lambda l: (
                    l.transfer_line_id.transfer_id.id or 0,
                    l.sale_line_id.order_id.id or 0,
                    l.sale_line_id.id or 0,
                    l.id or 0,
                )
            )

            remaining = qty_picked
            for line in same_code_lines:
                # Si Digip trae el producto con pickeado 0, eliminar la línea
                if remaining <= 0:
                    if line.transfer_line_id:
                        affected_transfer_lines |= line.transfer_line_id
                    message = _(
                        "El producto %s tiene cantidad pickeada 0 en Digip y se eliminó de la tarea."
                    ) % code
                    self.message_post(
                        body=message,
                        message_type='comment',
                        subtype_xmlid='mail.mt_note',
                    )
                    line.with_context(skip_wms_recalc=True).unlink()
                    continue
    
                take_qty = min(int(line.quantity or 0), remaining)
                line.write({
                    'quantity_picked': take_qty,
                    'quantity_controlled': take_qty,
                })

                if line.transfer_line_id:
                    affected_transfer_lines |= line.transfer_line_id
                remaining -= take_qty

        # También recalculamos líneas que quedaron en 0.
        affected_transfer_lines |= self.task_line_ids.mapped('transfer_line_id')
        if affected_transfer_lines:
            affected_transfer_lines.update_qty_pending_done_invoiced_batch()
        return True
    
    def assing_next_name(self):
        for record in self:
            record.name = self.env['ir.sequence'].next_by_code('wms.task')
            
    def calculate_bultos_demand(self):
        for record in self:
            total_bultos = 0
            if record.type in ('preparation', 'return'):
                for line in record.task_line_ids:
                    if line.bultos > 0:
                        total_bultos += line.bultos
            record.bultos_count = total_bultos
            
    def get_product_list(self):
        for record in self:
            grouped = {}
            for line in record.task_line_ids:
                if not line.quantity or line.quantity <= 0:
                    continue

                code = (line.product_id.default_code or '').strip()
                if not code:
                    raise UserError(_(
                        "El producto %s no tiene código interno."
                    ) % line.product_id.display_name)

                if code not in grouped:
                    grouped[code] = {
                        'articuloCodigo': code,
                        'unidades': 0,
                        'linea': "",
                        'lote': None,
                        'fechaVencimiento': None,
                        'minimoDiasVencimiento': 0,
                    }
                grouped[code]['unidades'] += int(line.quantity)
            return list(grouped.values())
        
    def check_eviado_digip(self):
        for record in self:
            is_pre = bool(record.partner_tag_ids.filtered(
                lambda t: (t.name or '').strip().upper() == 'PRE'
            ))
            if record.task_line_ids:
                for line in record.task_line_ids:
                    stock_erp = self.env['stock.erp'].search([('product_id', '=', line.product_id.id)], limit=1)     
                    if not stock_erp:
                        raise UserError(
                            'No existe stock ERP para el producto %s.'
                            % line.product_id.display_name
                        )               
                    disponible_de_envio = stock_erp.fisico_unidades - stock_erp.enviado_digip_unidades
                    if not is_pre and line.quantity > disponible_de_envio:
                           raise UserError(f'No se puede enviar la tarea {record.name} porque el producto [{line.product_id.default_code}] {line.product_id.name} no tiene disponibilidad de stock para prepararla. Borre la línea para que vuelva al pendiente y vuelva a enviar.')
                    #Acá solo se valida. El alta de enviado_digip_unidades la hace
                    #el recálculo cuando la tarea pasa a 'sent'.
                    
    def update_stock_move_erp_digip(self):
        """
        Mantiene el vínculo tarea <-> stock.moves.erp.
        Queda como red de seguridad: el vínculo ahora se crea junto con la línea
        de tarea, no recién al enviar a Digip.
        """
        self.mapped('task_line_ids')._link_tasks_to_stock_moves()

    def _get_invoice_proportions(self):
        self.ensure_one()

        return {
            'TIPO 1': (1.0, 0.0),
            'TIPO 2': (0.5, 0.5),
            'TIPO 3': (0.0, 1.0),
            'TIPO 4': (0.25, 0.75),
        }.get(self.invoicing_type, (1.0, 0.0))
        
    def _create_merge_invoice_by_kind(self, sale_ids, company, invoice_kind, proportion_blanco, proportion_negro, is_invoice_advanced=False):
        self.ensure_one()
        invoice_lines = []
        sequence = 1
        if not is_invoice_advanced:
            task_lines = self.task_line_ids.filtered(lambda line: line.sale_line_id and line.quantity_picked > 0)
        else:
            task_lines = self.task_line_ids.filtered(lambda line: line.sale_line_id and line.quantity > 0)

        for line in task_lines:
            if not is_invoice_advanced:
                qty_total = int(line.quantity_picked or 0)
            else:
                qty_total = int(line.quantity or 0)

            if qty_total <= 0:
                continue

            qty_blanco = int(math.floor(qty_total * proportion_blanco))
            qty_negro = qty_total - qty_blanco
            qty = qty_blanco if invoice_kind == 'blanco' else qty_negro
            # CLAVE: evita líneas en 0
            if qty <= 0:
                continue

            vals_line = line.sale_line_id._prepare_invoice_line(sequence=sequence)
            vals_line.update({
                'quantity': qty,
                'company_id': company.id,
            })

            if invoice_kind == 'blanco':
                taxes = line.sale_line_id.tax_id
                vals_line['tax_ids'] = [(6, 0, taxes.ids)] if taxes else False
            else:
                vals_line['tax_ids'] = False
                # Negro TIPO 2 y TIPO 4 con precio + IVA.
                # TIPO 3 mantiene precio.
                if self.invoicing_type != 'TIPO 3':
                    vals_line['price_unit'] = vals_line.get('price_unit', 0.0) * 1.21
            invoice_lines.append((0, 0, vals_line))
            sequence += 1

        # CLAVE: evita crear factura sin líneas
        if not invoice_lines:
            return self.env['account.move']
        base_sale = sale_ids[0]
        vals = base_sale._prepare_invoice()
        vals.update({
            'move_type': 'out_invoice',
            'company_id': company.id,
            'invoice_origin': ', '.join(sale_ids.mapped('name')),
            'invoice_user_id': base_sale.user_id.id,
            'invoice_payment_term_id': base_sale.payment_term_id.id,
            'fiscal_position_id': sale_ids[0].fiscal_position_id.id if sale_ids[0].fiscal_position_id else False,
            'currency_id': base_sale.currency_id.id,
            'partner_id': base_sale.partner_invoice_id.id,
            'partner_shipping_id': base_sale.partner_shipping_id.id,
            'invoice_line_ids': invoice_lines,
            'partner_bank_id': False,
            'wms_code': self.name,
            'narration': self._stract_note_sales(),
        })

        if 'task_id' in self.env['account.move']._fields:
            vals['task_id'] = self.id
            
        if 'task_ids' in self.env['account.move']._fields:
            vals['task_ids'] = [(6, 0, [self.id])]

        if 'is_merge' in self.env['account.move']._fields:
            vals['is_merge'] = True

        if 'sale_ids' in self.env['account.move']._fields:
            vals['sale_ids'] = [(6, 0, sale_ids.ids)]

        if 'transfer_id' in self.env['account.move']._fields:
            transfers = self.transfer_ids.filtered(lambda t: t.sale_id in sale_ids)
            if len(transfers) == 1:
                vals['transfer_id'] = transfers[0].id

        journal = self._get_merge_invoice_journal(company, invoice_kind)
        vals['journal_id'] = journal.id
        return self.env['account.move'].with_company(company).create(vals)
    
    def _validate_merge_invoice_sales(self, sale_ids):
        self.ensure_one()

        if len(set(sale_ids.mapped('partner_invoice_id').ids)) != 1:
            raise UserError(_("No se puede consolidar porque los pedidos tienen distinto cliente de facturación."))

        if len(set(sale_ids.mapped('payment_term_id').ids)) != 1:
            raise UserError(_("No se puede consolidar porque los pedidos tienen distinto plazo de pago."))

        if len(set(sale_ids.mapped('pricelist_id').ids)) != 1:
            raise UserError(_("No se puede consolidar porque los pedidos tienen distinta lista de precios."))

        if len(set(sale_ids.mapped('currency_id').ids)) != 1:
            raise UserError(_("No se puede consolidar porque los pedidos tienen distinta moneda."))

    def _get_merge_invoice_journal(self, company, invoice_kind):
        self.ensure_one()

        domain = [
            ('type', '=', 'sale'),
            ('company_id', '=', company.id),
        ]

        if invoice_kind == 'blanco':
            journal = self.env['account.journal'].search(
                domain + [('code', '=', '00010')],
                limit=1,
            )
            if journal:
                return journal

        journal = self.env['account.journal'].search(domain, limit=1)

        if not journal:
            raise UserError(_(
                "No se encontró diario de ventas para la compañía %s."
            ) % company.name)

        return journal    



    #--------------------------------------------------
    #
    #                    ACCIONES
    #
    #--------------------------------------------------
    def action_open_task_invoices(self):
        self.ensure_one()

        invoices = self.env['account.move'].search([
            ('move_type', '=', 'out_invoice'),
            ('state', '!=', 'cancel'),
            '|',
            ('task_id', '=', self.id),
            ('task_ids', 'in', self.id),
        ])

        if not invoices:
            return {
                'type': 'ir.actions.act_window',
                'name': _('Facturas'),
                'res_model': 'account.move',
                'view_mode': 'tree,form',
                'views': [(False, 'tree'), (False, 'form')],
                'domain': [('id', '=', 0)],
                'target': 'current',
                'context': {
                    'default_task_id': self.id,
                    'default_task_ids': [(6, 0, [self.id])],
                },
            }

        if len(invoices) == 1:
            return {
                'type': 'ir.actions.act_window',
                'name': _('Factura'),
                'res_model': 'account.move',
                'view_mode': 'form',
                'views': [(False, 'form')],
                'res_id': invoices.id,
                'target': 'current',
            }

        return {
            'type': 'ir.actions.act_window',
            'name': _('Facturas'),
            'res_model': 'account.move',
            'view_mode': 'tree,form',
            'views': [(False, 'tree'), (False, 'form')],
            'domain': [('id', 'in', invoices.ids)],
            'target': 'current',
        }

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

    def action_open_wms_transfers(self):
        self.ensure_one()
        if not self.transfer_ids:
           return False

        return {
           'type': 'ir.actions.act_window',
           'name': _('Transferencias WMS'),
           'res_model': 'wms.transfer',
           'view_mode': 'tree,form',
           'domain': [('id', 'in', self.transfer_ids.ids)],
           'target': 'current',
        }
    
    def action_send_task_to_digip(self):   
        #VALIDAR CLIENTE BLOQUEADO
        self.action_validate_partner()
        for record in self:
            codigo_envio = ""    
            if record.state_preparation in ['cancel', 'undone']:
                raise UserError(_("No se puede enviar la tarea a Digip porque su estado es '%s'.") % record.state_preparation)
            
            if record.digip_state != 'no':
                continue 
            
            if record.type != 'reception':
                #IS MERGE
                if not record.is_merge:
                    codigo_envio = record.transfer_id.sale_id.name or ""
                else:
                    sale = record.transfer_ids.mapped('sale_id')
                    codigo_envio_list = [name for name in sale.mapped('name') if name]
                    codigo_envio = " - ".join(codigo_envio_list)[:232]

                note = record._stract_note_sales()
                #VERIFICAR CLIENTE
                record.create_update_cliente()
                record.create_update_ubicacion()
                    
                task = {
                    "codigo": record.name,
                    "clienteUbicacionCodigo": "u"+str(record.partner_address_id.id),
                    "fecha": str(fields.Date.context_today(self)),
                    "estado": "Pendiente",
                    "observacion": note,
                    "servicioDeEnvioTipo": "Propio",
                    "codigoDeEnvio": codigo_envio,
                }

                record.check_eviado_digip()
                product_list = record.get_product_list()
                task["items"] = product_list
                record.post_digip(task)
                record.digip_state = 'sent'
                #Actualizar las cantidades pendientes en las líneas de transferencia para que reflejen la cancelación                
                transfer_lines = record.task_line_ids.mapped('transfer_line_id')
                transfer_lines.update_qty_pending_done_invoiced_batch()
                record.update_stock_move_erp_digip()
                record.crear_tms_stock_picking(internal=True)
                record.action_enviar_compartido()
            elif record.transfer_id.purchase_id:
                #COMPRA: EN DIGIP SE CARGA COMO DOCUMENTO DE RECEPCIÓN, NO COMO PEDIDO
                record.create_update_proveedor()
                payload = record._prepare_documento_recepcion()
                record.post_digip_recepcion(payload)
                record.write({'digip_state': 'sent'})
            else:
                #EN RECEPCIÓN EL DOCUMENTO ES EL PEDIDO DE COMPRA, NO LA VENTA
                purchase = record.transfer_id.purchase_id
                codigo_envio = (purchase.name or record.origin or "")[:232]
                note = record.origin or record.name
                #VERIFICAR PROVEEDOR
                record.create_update_cliente()
                record.create_update_ubicacion()
                    
                task = {
                    "codigo": record.name,
                    "clienteUbicacionCodigo": "u"+str(record.partner_address_id.id),
                    "fecha": str(fields.Date.context_today(self)),
                    "estado": "Pendiente",
                    "observacion": note,
                    "servicioDeEnvioTipo": "Propio",
                    "codigoDeEnvio": codigo_envio,
                }

                product_list = record.get_product_list()
                task["items"] = product_list
                record.post_digip(task)
                record.write({'digip_state': 'sent'})

    def post_digip(self, task):
        headers = {}
        url = self.env['ir.config_parameter'].sudo().get_param('digipwms-v2.url') 
        headers["x-api-key"] = self.env['ir.config_parameter'].sudo().get_param('digipwms.key')    
        try:
            response = requests.post(
                f'{url}/v2/Pedidos',
                headers=headers,
                json=task,
                timeout=30
            )
        except requests.exceptions.RequestException as e:
            raise UserError('Error de conexión al enviar a Digip: %s' % str(e))

        if response.status_code == 201:
            return True

        raise UserError('Error al enviar a Digip la tarea. ERROR_CODE: %s - ERROR: %s' % (response.status_code, response.text))

    def _prepare_documento_recepcion(self):
        self.ensure_one()
        purchase = self.transfer_id.purchase_id
        #REUTILIZA get_product_list: AGRUPA POR CÓDIGO Y VALIDA default_code
        detalle = [
            {
                "CodigoArticulo": item['articuloCodigo'],
                "Unidades": item['unidades'],
            }
            for item in self.get_product_list()
        ]
        if not detalle:
            raise UserError(_("La tarea %s no tiene líneas con cantidad para enviar a Digip.") % self.name)

        return {
            "Numero": self.name,
            "Factura": self.purchase_remito or "",
            "Fecha": str(fields.Date.context_today(self)),
            "CodigoProveedor": 'o%s' % self.partner_id.id,
            "Proveedor": self.partner_id.name or "",
            "Observacion": purchase.name or self.origin or self.name,
            "DocumentoRecepcionTipo": "remito",
            "RecepcionTipo": "abastecimiento",
            "DocumentoRecepcionDetalleRequest": detalle,
        }

    def post_digip_recepcion(self, payload):
        url = self.env['ir.config_parameter'].sudo().get_param('digipwms.url')
        if not url:
            raise UserError(_("No está configurado el parámetro digipwms.url."))
        headers = {"x-api-key": self.env['ir.config_parameter'].sudo().get_param('digipwms.key')}
        try:
            response = requests.post(
                '%s/v1/DocumentoRecepcion' % url.rstrip('/'),
                headers=headers,
                json=payload,
                timeout=30
            )
        except requests.exceptions.RequestException as e:
            raise UserError('Error de conexión al enviar la recepción a Digip: %s' % str(e))

        if response.status_code in (200, 201):
            return True

        raise UserError('Error al enviar a Digip el documento de recepción. ERROR_CODE: %s - ERROR: %s' % (response.status_code, response.text))

    def update_tasks_state(self):
        sent_tasks = self.env['wms.task'].search([('digip_state', 'in', ('sent', 'pending', 'preparation'))])

        if sent_tasks:
            for task in sent_tasks:
                task.get_digip_state()
    
    def action_receive_task_digip(self):
        #VALIDAR CLIENTE BLOQUEADO
        self.action_validate_partner()
        for task in self:
            if task.state_preparation in ['cancel', 'undone']:
                raise UserError(_("No se puede enviar la tarea a Digip porque su estado es '%s'.") % task.state_preparation)

            if task.digip_state not in ('sent','pending', 'preparation'):
                continue
            if task.type != 'reception':
                task.get_digip()
                task.get_digip_preparations()
                task.consume_stock()
                task.increase_sale_qty_delivered()
                task.actualizar_tms_ruteo_hdr()
                task.action_update_declared_value()
                task._create_product_moves()
            elif task.type == 'reception':
                task.get_digip()
                task.get_digip_preparations()
        return True
    
    def get_digip(self):
        for task in self:
            url = self.env['ir.config_parameter'].sudo().get_param('digipwms-v2.url')
            api_key = self.env['ir.config_parameter'].sudo().get_param('digipwms.key')
            headers = {"x-api-key": api_key}
            params = {"PedidoCodigo": task.name}

            try:
                response = requests.get(
                    f"{url}/v2/Pedidos",
                    headers=headers,
                    params=params,
                    timeout=30
                )
            except requests.exceptions.RequestException as e:
                raise UserError(
                    'Error de conexión al obtener datos de Digip: %s' % str(e)
                )

            if response.status_code != 200:
                raise UserError(_("Digip devolvió %s: %s") % (response.status_code, response.text))

            data = response.json()
            if not data:
                raise UserError(_("Digip no devolvió resultados para PedidoCodigo=%s") % task.name)

            pedido = data[0]
            if pedido.get("estado") not in ("RemitidoExterno", "Completo"):
                raise UserError(_("El pedido todavía no fue preparado (estado: %s).") % (pedido.get("estado"),))

            items = pedido.get("items") or []
            if not items:
                raise UserError(_("El pedido en Digip no tiene items."))

            picked_by_code = {}
            for item in items:
                code = ((item.get("articulo") or {}).get("codigo") or "").strip()
                qty_picked = int(item.get("unidadesSatisfecha") or 0)
                if not code:
                    continue

                picked_by_code[code] = picked_by_code.get(code, 0) + qty_picked

            # Esto va FUERA del for item
            task._apply_picked_qty_by_code(picked_by_code)
            task.write({
                "digip_state": "received",
                "date_done": fields.Date.context_today(self),
            })
            if task.type != 'reception':
                task._sync_sale_lines_wms_qtys()
            elif task.type == 'reception':
                task.receive_supplies_stock()
                task.state_preparation = 'received'
                #RECALCULAR DESPUÉS DE digip_state='received', PORQUE qty_done
                #SOLO SUMA LO PICKEADO DE TAREAS YA RECIBIDAS
                task.mapped('task_line_ids.transfer_line_id') \
                    .update_qty_pending_done_invoiced_batch()
                task._sync_purchase_lines_wms_qtys()
        return True

    def get_digip_state(self):
        url = self.env['ir.config_parameter'].sudo().get_param('digipwms-v2.url')
        api_key = self.env['ir.config_parameter'].sudo().get_param('digipwms.key')
        headers = {"x-api-key": api_key}
        params = {"PedidoCodigo": self.name}
        response = requests.get(f"{url}/v2/Pedidos", headers=headers, params=params, timeout=30)
        if response.status_code != 200:
            raise UserError(_("Digip devolvió %s: %s") % (response.status_code, response.text))

        data = response.json()
        pedido = data[0]
        digip_state = pedido.get("estado")

        if digip_state == 'Pendiente':
            self.digip_state = 'pending'
        elif digip_state == 'EnPreparacion':
            self.digip_state = 'preparation'
        elif digip_state == 'Completo':
            self.get_digip()
            self.get_digip_preparations()
            self._sync_sale_lines_wms_qtys()

    def get_digip_state2(self):
        url = self.env['ir.config_parameter'].sudo().get_param('digipwms-v2.url')
        api_key = self.env['ir.config_parameter'].sudo().get_param('digipwms.key')

        headers = {"x-api-key": api_key}
        params = {"PedidoCodigo": self.name}

        response = requests.get(f"{url}/v2/Pedidos", headers=headers, params=params, timeout=30)
        if response.status_code != 200:
            raise UserError(_("Digip devolvió %s: %s") % (response.status_code, response.text))

        data = response.json()

        if not data:
            raise UserError(_("Digip no devolvió resultados para PedidoCodigo=%s") % self.name)

        pedido = data[0]
        digip_state = pedido.get("estado")

        if digip_state == 'Pendiente':
            self.digip_state = 'pending'
        elif digip_state == 'Preparacion':
            self.digip_state = 'preparation'
        elif digip_state == 'Completo':
            self.get_digip()
            self.get_digip_preparations()
        elif digip_state == 'RemitidoExterno':
            self.digip_state = 'remitido'

    def send_remitido(self):
        headers = {}
        payload = {
            'codigo': self.name
        }
        url = self.env['ir.config_parameter'].sudo().get_param('digipwms-v2.url')
        headers["x-api-key"] = self.env['ir.config_parameter'].sudo().get_param('digipwms.key')        
        response = requests.post(f'{url}/v2/Pedidos/Remitido', headers=headers, json=payload)

        if response.status_code == 200:
            self.digip_state = 'remitido'
        
    def actualizar_tms_ruteo_hdr(self):
        for record in self:
            bultos_reales = record.packages_count or record.bultos_prepared or 0.0

            tms_stock_picking = self.env['tms.stock.picking'].search([
                ('wms_task_id', '=', record.id)
            ], limit=1)

            if tms_stock_picking:
                tms_stock_picking.write({
                    'bulk_picking': bultos_reales,
                    'cantidad_bultos': bultos_reales,
                    'estado_digip': record.digip_state,
                })

            tms_roadmap_line = self.env['tms.roadmap.line'].search([
                ('wms_task_id', '=', record.id),
                ('is_canceled', '=', False)
            ], limit=1)

            if tms_roadmap_line:
                tms_roadmap_line.write({
                    'bulk_picking': bultos_reales,
                })

    def get_digip_preparations(self):
        for task in self:
            url         = self.env['ir.config_parameter'].sudo().get_param('digipwms-v2.url')
            api_key     = self.env['ir.config_parameter'].sudo().get_param('digipwms.key')
            headers     = {"x-api-key": api_key}
            params      = {"PedidoCodigo": task.name}
            response    = requests.get(f"{url}/v2/Preparaciones/ContenedoresDetalle", headers=headers, params=params, timeout=30)
            if response.status_code != 200:
                raise UserError(_("Digip devolvió %s: %s") % (response.status_code, response.text))

            data            = response.json()
            total_packages  = sum(
                cont.get("cantidadBulto", 0)
                for cont in data.get("contenedores", [])
            )
            task.packages_count = total_packages

    def send_and_receive_digip(self):
        ok = []
        errores = []
        self.action_validate_partner()

        for record in self:
            try:
                if record.state_preparation in ['cancel', 'undone']:
                    continue

                with self.env.cr.savepoint():
                    if record.digip_state == 'no':
                        record.action_send_task_to_digip()
                        ok.append(record.name)

                    elif record.digip_state == 'sent':
                        record.action_receive_task_digip()
                        ok.append(record.name)

            except Exception as e:
                error_msg = e.args[0] if getattr(e, 'args', False) else str(e)
                errores.append("%s: %s" % (record.name, error_msg))

        if errores:
            detalle_errores = "<br/>".join(errores)

            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': 'Digip procesado con errores',
                    'message': (
                        'Procesados correctamente: %s.<br/>'
                        'Con error: %s.<br/><br/>'
                        '<b>Detalle:</b><br/>%s'
                    ) % (len(ok), len(errores), detalle_errores),
                    'type': 'warning',
                    'sticky': True,
                }
            }

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Digip',
                'message': 'Todos los registros fueron procesados correctamente.',
                'type': 'success',
                'sticky': True,
            }
        }

    def action_print_remito(self):
        self.ensure_one()
        #validar la tarea que tenga date_done, task_line_ids.lot y invoicing_type para generar el remito
        if not self.date_done:
            raise UserError(_("La tarea debe tener una fecha de finalización para generar el remito."))
        #if not self.task_line_ids.filtered(lambda l: l.lot):
        #    raise UserError(_("Todas las líneas de la tarea deben tener lote para generar el remito."))
        if not self.invoicing_type:
            raise UserError(_("La tarea debe tener un tipo de facturación para generar el remito."))
        if self.digip_state == 'received':
            self.send_remitido()
            self.digip_state = 'remitido'
            
        return {
            'type': 'ir.actions.act_url',
            'url': f'/nremito/auto/{self.id}',
            'target': 'new',
        }

    def action_create_invoice_from_picking_smart(self):
        self.ensure_one()

        if self.is_merge:
            return self._action_create_invoice_from_merge_consolidated()

        return self.action_create_invoice_from_picking()
    
    def action_create_invoice_advanced(self):
        self.ensure_one()

        if self.is_merge:
            return self._action_create_invoice_from_merge_consolidated(is_invoice_advanced=True)

        return self.action_create_invoice_from_picking(is_invoice_advanced=True)
        
    def _action_create_invoice_from_merge_consolidated(self, is_invoice_advanced=False):
        self.ensure_one()

        if not self.is_merge:
            return self.action_create_invoice_from_picking(is_invoice_advanced=is_invoice_advanced)

        if self.invoice_state == 'invoiced':
            raise UserError(_("La tarea ya fue facturada."))

        if self.digip_state not in ('received', 'remitido', 'completed'):
            raise UserError(_("La tarea debe estar recibida para generar la factura."))


        sale_ids = self.task_line_ids.mapped('sale_line_id.order_id')

        if not sale_ids:
            raise UserError(_("La tarea mergeada no tiene líneas vinculadas a pedidos de venta."))

        self._validate_merge_invoice_sales(sale_ids)

        proportion_blanco, proportion_negro = self._get_invoice_proportions()

        invoices = self.env['account.move']

        company_blanca = self.company_id
        company_negra = self.env['res.company'].browse(1)

        if proportion_blanco > 0:
            invoice_blanca = self._create_merge_invoice_by_kind(
                sale_ids=sale_ids,
                company=company_blanca,
                invoice_kind='blanco',
                proportion_blanco=proportion_blanco,
                proportion_negro=proportion_negro,
                is_invoice_advanced=is_invoice_advanced
            )
            invoices |= invoice_blanca

        if proportion_negro > 0:
            invoice_negra = self._create_merge_invoice_by_kind(
                sale_ids=sale_ids,
                company=company_negra,
                invoice_kind='negro',
                proportion_blanco=proportion_blanco,
                proportion_negro=proportion_negro,
                is_invoice_advanced=is_invoice_advanced
            )
            invoices |= invoice_negra

        if not invoices:
            raise UserError(_("No hay cantidades preparadas para facturar."))

        self.invoice_state = 'invoiced'
        self._sync_sale_lines_wms_qtys()
        if len(invoices) == 1:
            return {
                'type': 'ir.actions.act_window',
                'name': _('Factura'),
                'res_model': 'account.move',
                'view_mode': 'form',
                'views': [(False, 'form')],
                'res_id': invoices.id,
                'target': 'current',
            }

        return {
            'type': 'ir.actions.act_window',
            'name': _('Facturas'),
            'res_model': 'account.move',
            'view_mode': 'tree,form',
            'views': [(False, 'tree'), (False, 'form')],
            'domain': [('id', 'in', invoices.ids)],
            'target': 'current',
        }

        
    def _build_remito_pdf(self, task, proportion, company_id, type):
        remito = self._prepare_remito_data(task, proportion, company_id, type)
        rcoords = self.get_new_remito_coords()
        config_param = self.env['ir.config_parameter']
        left = int(config_param.sudo().get_param('remito_margen_left'))
        right = int(config_param.sudo().get_param('remito_margen_right'))
        top = int(config_param.sudo().get_param('remito_margen_top'))
        bottom = int(config_param.sudo().get_param('remito_margen_bottom'))

        buffer = BytesIO()
        c = canvas.Canvas(buffer, pagesize=A4)

        # ----------- FUNCIONES PARA HEADER Y TABLA -----------
        def draw_header():
            c.setLineWidth(1)
            container_x = int(config_param.sudo().get_param('container_x'))
            container_y = int(config_param.sudo().get_param('container_y'))
            container_width = right - left
            container_height = int(config_param.sudo().get_param('container_h'))
            c.roundRect(container_x, container_y, container_width, container_height, radius=10)

            c.setFont("Helvetica-Bold", 13)
            c.drawString(rcoords['fecha_x'], rcoords['fecha_y'], "FECHA: " + (remito.get('date', "")))
            c.setFont("Helvetica", 10)
            c.drawString(rcoords['cliente_x'], rcoords['cliente_y'], f"Cliente: {remito['client']['name']}")
            c.drawString(rcoords['direccion_x'], rcoords['direccion_y'], f"Dirección: {remito['client']['address']}")
            c.drawString(rcoords['localidad_x'], rcoords['localidad_y'], f"Localidad: {remito['client']['location']}")
            c.drawString(rcoords['iva_x'], rcoords['iva_y'], f"IVA: {remito['client']['iva']}")
            c.drawString(rcoords['cuit_x'], rcoords['cuit_y'], f"CUIT: {remito['client']['cuit']}")
            c.drawString(rcoords['transporte_x'], rcoords['transporte_y'], f"Transporte: {remito['destination']['name']}")
            c.drawString(rcoords['transporte2_x'], rcoords['transporte2_y'], f"{remito['destination']['address']}")
            c.drawString(rcoords['pedido_x'], rcoords['pedido_y'], f"Pedido: {remito['origin']}")
            c.drawString(rcoords['transferencia_x'], rcoords['transferencia_y'], f"Tarea: {remito['task_name']}")

        def draw_table_headers():
            tabla_top = top
            tabla_left = left
            tabla_right = right
            tabla_bottom = bottom
            col_bultos = left + 10
            col_codigo = left + 55
            col_producto = left + 100
            col_lote = left + 380
            col_unidades = right - 50

            c.setLineWidth(1)
            c.roundRect(tabla_left, tabla_bottom, tabla_right - tabla_left, tabla_top - tabla_bottom, radius=10)
            c.line(col_codigo-10, tabla_top, col_codigo-10, tabla_bottom)
            c.line(col_producto-9, tabla_top, col_producto-10, tabla_bottom)
            c.line(col_lote, tabla_top, col_lote, tabla_bottom)        
            c.line(col_unidades, tabla_top, col_unidades, tabla_bottom)

            c.setFont("Helvetica-Bold", 9)
            c.drawString(col_bultos -1, tabla_top - 15, "Bultos")
            c.drawString(col_codigo-1, tabla_top - 15, "Código")
            c.drawString(col_producto, tabla_top - 15, "Descripción")
            c.drawString(col_lote +10, tabla_top - 15, "Despacho")
            c.drawString(col_unidades+5, tabla_top - 15, "Unidades")
            c.line(tabla_left, tabla_top - 20, tabla_right, tabla_top - 20)
            return tabla_top, tabla_left, tabla_right, tabla_bottom, col_bultos, col_codigo, col_producto, col_lote, col_unidades

        def draw_footer():
            c.setFont("Helvetica-Bold", 10)
            c.drawString(left, bottom - 20, f"Cantidad de Bultos: {remito.get('total_bultos', 0):.2f}")
            c.drawString(left + 200, bottom - 20, f"Cantidad UXB: {remito.get('total_units', 0):.2f}")
            if remito.get('total_value'):
                c.drawString(right - 120, bottom - 20, f"Total: $ {remito['total_value']:,.2f}")

        # ----------- MAIN LOOP: MULTI-PÁGINA -----------
        max_rows_per_page = 32
        row_height = 13

        line_lines = remito['line_lines']
        num_lines = len(line_lines)
        line_idx = 0

        while line_idx < num_lines:
            draw_header()
            tabla_top, tabla_left, tabla_right, tabla_bottom, col_bultos, col_codigo, col_producto, col_lote, col_unidades = draw_table_headers()
            y = tabla_top - 35

            for row in range(max_rows_per_page):
                if line_idx >= num_lines or y < tabla_bottom + row_height:
                    break
                linea = line_lines[line_idx]
                c.setFont("Helvetica", 8)
                c.drawString(col_bultos+1, y, f"{linea['bultos']:.2f}")
                c.drawString(col_codigo, y, linea['code'])
                c.drawString(col_producto, y, linea['description'])
                c.drawString(col_lote +10, y, linea['lote'] or '')
                c.drawRightString(col_unidades + 35, y, f"{int(linea['unidades'])}")
                y -= row_height
                line_idx += 1

            # FOOTER (al pie de cada página)
            draw_footer()
            if line_idx < num_lines:
                c.showPage()

        c.save()
        pdf = buffer.getvalue()
        buffer.close()
        return pdf

    def get_new_remito_coords(self):
        remito_coords = self.env['remito.coords'].search([], limit=1)

        if remito_coords:

            return {            
                'fecha_x': remito_coords.fecha_x,
                'fecha_y': remito_coords.fecha_y,
                'cliente_x': remito_coords.cliente_x,
                'cliente_y': remito_coords.cliente_y,                
                'direccion_x': remito_coords.direccion_x,
                'direccion_y': remito_coords.direccion_y,                
                'localidad_x': remito_coords.localidad_x,
                'localidad_y': remito_coords.localidad_y,                
                'iva_x': remito_coords.iva_x,
                'iva_y': remito_coords.iva_y,                
                'cuit_x': remito_coords.cuit_x,
                'cuit_y': remito_coords.cuit_y,                
                'tel_x': remito_coords.tel_x,
                'tel_y': remito_coords.tel_y,                
                'transporte_x': remito_coords.transporte_x,
                'transporte_y': remito_coords.transporte_y,            
                'transporte2_x': remito_coords.transporte2_x,
                'transporte2_y': remito_coords.transporte2_y,               
                'pedido_x': remito_coords.pedido_x,
                'pedido_y': remito_coords.pedido_y,
                'transferencia_x': remito_coords.transferencia_x,
                'transferencia_y': remito_coords.transferencia_y,
                'wms_x': remito_coords.wms_x,
                'wms_y': remito_coords.wms_y,
                'bultos_x': remito_coords.bultos_x,
                'bultos_y': remito_coords.bultos_y,
                'cod_x': remito_coords.cod_x,
                'cod_y': remito_coords.cod_y,
                'descripcion_x': remito_coords.descripcion_x,
                'descripcion_y': remito_coords.descripcion_y,
                'despacho_x': remito_coords.despacho_x,
                'despacho_y': remito_coords.despacho_y,
                'unidades_x': remito_coords.unidades_x,
                'unidades_y': remito_coords.unidades_y,
                'cantidad_bultos_x': remito_coords.cantidad_bultos_x,
                'cantidad_bultos_y': remito_coords.cantidad_bultos_y,
                'cantidad_paquetes_x': remito_coords.cantidad_paquetes_x,
                'cantidad_paquetes_y': remito_coords.cantidad_paquetes_y,
                'valor_declarado_x': remito_coords.valor_declarado_x,
                'valor_declarado_y': remito_coords.valor_declarado_y,
            }

    # INVOICE
    def action_create_invoice_from_picking(self, is_invoice_advanced=False):
        self.ensure_one()

        # if self.is_merge:
        #     sale_ids = self.transfer_ids.mapped('sale_id') #ejemplo: transfer_ids = [transfer1, transfer2], sale_ids = [sale1, sale2]
        #     invoice_user_id = sale_ids[0].user_id 
        #else:
        sale_id = self.transfer_id.sale_id
        invoice_user_id = sale_id.user_id
        if not sale_id:
            raise UserError("La transferencia no está vinculada a ningún pedido de venta.")

        tipo = self.invoicing_type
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

        for line in self.task_line_ids:
            if not line.sale_line_id:
                continue

            if (line.quantity == 0 or line.quantity_picked == 0) and not is_invoice_advanced:
                continue

            base_vals = line.sale_line_id._prepare_invoice_line(sequence=sequence)
            if not is_invoice_advanced:
                qty_total = int(line.quantity_picked or 0)
                qty_blanco = int(math.floor(qty_total * proportion_blanco))
                qty_negro = qty_total - qty_blanco
            else:
                qty_total = int(line.quantity or 0)
                qty_blanco = int(math.floor(qty_total * proportion_blanco))
                qty_negro = qty_total - qty_blanco

            if qty_blanco > 0:
                blanco_vals = base_vals.copy()
                blanco_vals['quantity'] = qty_blanco
                blanco_vals['company_id'] = company_blanca.id
                taxes = line.sale_line_id.tax_id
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
            
            if self.is_merge:
                vals_blanco['sale_ids'] = [(6, 0, self.transfer_ids.mapped('sale_id').ids)]
                vals_blanco['is_merge'] = True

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
            if self.is_merge:
                vals_negro['sale_ids'] = [(6, 0, self.transfer_ids.mapped('sale_id').ids)]
                vals_negro['is_merge'] = True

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
        invoices.write({
            'invoice_origin': self.origin or self.name,
        })

        self.invoice_ids = [(6, 0, invoices.ids)]
        self.write({'invoice_state': 'invoiced', 'is_invoice_advanced': is_invoice_advanced})
        self._sync_sale_lines_wms_qtys()

        if len(self.invoice_ids) == 1:
            return {
                'name': "Factura generada",
                'type': 'ir.actions.act_window',
                'res_model': 'account.move',
                'view_mode': 'form',
                'res_id': self.invoice_ids[0].id,
            }
        else:
            return {
                'name': "Facturas generadas",
                'type': 'ir.actions.act_window',
                'res_model': 'account.move',
                'view_mode': 'tree,form',
                'domain': [('id', 'in', self.invoice_ids.ids)],
            }
    
    def action_open_tms_roadmap_modal(self):
        self.ensure_one()

        Roadmap = self.env["tms.roadmap"]
        roadmap = Roadmap.search([("wms_task_id", "=", self.id)], limit=1)

        ctx = dict(self.env.context or {})
        bultos_verificados = sum(self.task_line_ids.mapped('quantity_picked')) / self.task_line_ids[0].transfer_line_id.uxb if self.task_line_ids else 0
        bultos_demandados = sum(self.task_line_ids.mapped('quantity')) / self.task_line_ids[0].transfer_line_id.uxb if self.task_line_ids else 0
        ctx.update({
            # defaults para crear (si no existe)
            "default_wms_task_id": self.id,
            "default_partner_id": self.partner_id.id if self.partner_id else False,
            "default_date": fields.Date.context_today(self),
            "default_direction": self.carrier_id.address if getattr(self, "carrier_id", False) else False,
            "default_in_ruta": True,
            "default_bulto_count": bultos_demandados,
            "default_bulto_count_verified": bultos_verificados,
        })

        action = {
            "name": _("Hoja de Ruta"),
            "type": "ir.actions.act_window",
            "res_model": "tms.roadmap",
            "view_mode": "form",
            "target": "new",
            "context": ctx,
        }

        if roadmap:
            action["res_id"] = roadmap.id
        else:
            view = self.env.ref("tms_service.view_tms_roadmap_form_modal", raise_if_not_found=False)
            if view:
                action["views"] = [(view.id, "form")]
        return action

    def _prepare_invoice_base_vals(self, company):
        invoice_date_due = fields.Date.context_today(self)
        #MERGE 
        if self.is_merge:
            sale_ids = self.transfer_ids.mapped('sale_id')
            pricelist_id = sale_ids[0].pricelist_id
            special_price = sale_ids[0].special_price
            payment_term_id = sale_ids[0].payment_term_id
            partner_invoice_id = sale_ids[0].partner_invoice_id
            fiscal_position_id = sale_ids[0].fiscal_position_id.id if sale_ids[0].fiscal_position_id else False
        else:
            sale_id = self.transfer_id.sale_id
            payment_term_id = sale_id.payment_term_id
            pricelist_id = sale_id.pricelist_id
            special_price = sale_id.special_price
            partner_invoice_id = sale_id.partner_invoice_id
            fiscal_position_id = sale_id.fiscal_position_id.id if sale_id.fiscal_position_id else False

        if payment_term_id:
            extra_days = max(payment_term_id.line_ids.mapped('days') or [0])
            invoice_date_due = self.set_due_date_plus_x(extra_days)
        
        return {
            'move_type': 'out_invoice',
            'partner_id': partner_invoice_id.id,
            'partner_shipping_id': self.partner_address_id.id,
            'invoice_date': fields.Date.context_today(self),
            'invoice_date_due': invoice_date_due,
            'company_id': self.company_id.id,
            'currency_id': self.company_id.currency_id.id,
            'invoice_origin': self.origin or self.name,
            'payment_reference': self.name,
            'fiscal_position_id': fiscal_position_id,
            'invoice_payment_term_id': payment_term_id.id,
            'wms_code': self.name,
            'pricelist_id': pricelist_id.id,
            'special_price': special_price,
            'transfer_id': self.transfer_id.id if self.transfer_id else False,
            'narration': self._stract_note_sales(),
        }
    
    def set_due_date_plus_x(self, x):
        today = fields.Date.context_today(self)
        new_date = today + timedelta(days=x)
        return new_date

    def action_validate_partner(self):
        for record in self:
            if record.partner_id:
                wms_partner_blocked = self.env['wms.partner.blocked'].search([('partner_id', '=', record.partner_id.id)], limit=1)
                if wms_partner_blocked:
                    if wms_partner_blocked.is_debtor:
                        raise ValidationError(_("El cliente: %s, de esta tarea tiene deudas pendientes, No se puede continuar con el proceso.") % record.partner_id.name)
                    elif wms_partner_blocked.is_not_receive:
                        raise ValidationError(_("El cliente: %s, de esta tarea no recibe, No se puede continuar con el proceso.") % record.partner_id.name)

    def action_forzar_envio_compartido(self):
        for record in self:
            record.action_enviar_compartido(envio_forzar=True)
            
    def action_enviar_compartido(self, envio_forzar=False):
        for record in self:
            if record.partner_tag_ids.filtered(lambda t: t.name == 'GC'): #ejemplo 
                continue  # No enviar al compartido si el cliente tiene la etiqueta 'GC'
                
            if record.digip_state == 'no' and not envio_forzar:
                raise ValidationError(
                    _("El remito %s debe estar enviado a DIGIP para mandar al compartido.") % record.name
                )

            if record.shared_route == 'si' and not envio_forzar:
                raise ValidationError(
                    _("El remito con la Tarea %s ya fue enviado al compartido anteriormente.") % record.name
                )

            origin = record._get_task_origin_text()
            ref = record._get_task_transfer_ref_text()
            direccion_entrega = record._get_task_delivery_address_text()
            cliente = ""
            if record.partner_address_id:
                cliente = record.partner_address_id.display_name or ""
            try:
                values = [
                    "",                                                     # A
                    record._fmt_dt_local(record.create_date),               # B Fecha creación
                    record.name or "",                                      # C Tarea WMS
                    origin,                                                 # D Pedido/s origen
                    ref,                                                    # E Transferencia/s
                    cliente,                                                # F Cliente / dirección
                    round(record._get_task_logistic_bultos(), 2) or "",     # G Bultos
                    record._get_task_logistic_line_count(),                 # H Líneas agrupadas producto+lote
                    "",                                                     # I
                    "",                                                     # J
                    "", "", "", "",                                        # K L M N
                    "", "",                                                # O P
                    record.partner_address_id.industry_id.name or "",       # Q Rubro / industria
                    record.carrier_id.name or "",                           # R Transporte
                    direccion_entrega,                                      # S Dirección entrega final
                    record.partner_address_id.street or "",                 # T Calle
                    record.partner_address_id.zip or "",                    # U CP
                    record.partner_address_id.city or "",                   # V Ciudad
                    "0",                                                    # W
                    record.company_id.name or "",                           # X Compañía
                ]

                enviado = record.env["google.sheets.client"].append_row(values)
                if enviado == 200 and record.shared_route == 'no':
                    record.write({'shared_route': 'si'})
            except Exception as e:
                raise ValidationError(
                    _("Fallo enviando a Google Sheets para picking %s: %s") % (record.name, e)
                )
                
    def crear_tms_stock_picking(self, internal=False):
        tms_ids = []

        for record in self:
            tms = record.env['tms.stock.picking'].search([
                ('wms_task_id', '=', record.id)
            ], limit=1)

            if not tms:
                direccion_entrega = record._get_task_delivery_address_text()
                origin = record._get_task_origin_text()
                sale_ids = record._get_task_sales()
                sale_id = sale_ids[0] if sale_ids else False

                vals = {
                    'wms_task_id': record.id,
                    'fecha_entrega': False,
                    'fecha_envio_wms': record.create_date,
                    'codigo_wms': record.name,
                    'doc_origen': origin,
                    'partner_id': record.partner_id.id,
                    'partner_address_id': record.partner_address_id.id,
                    'cantidad_bultos': record._get_task_logistic_bultos(),
                    'cantidad_lineas': record._get_task_logistic_line_count(),
                    'carrier_id': record.carrier_id.id,
                    'observaciones': '',
                    'industry_id': record.partner_address_id.industry_id.id,
                    'ubicacion': '',
                    'estado_digip': record.digip_state,
                    'estado_despacho': 'in_preparation',
                    'sale_id': sale_id.id if sale_id else False,
                    'fecha_despacho': False,
                    'observacion_despacho': False,
                    'contacto_calle': record.partner_address_id.street or False,
                    'direccion_entrega': direccion_entrega,
                    'contacto_cp': record.partner_address_id.zip or False,
                    'contacto_ciudad': record.partner_address_id.city or False,
                    'company_id': record.company_id.id if record.company_id else False,
                    'user_id': record.env.user.id,
                }

                # Opcional: si en tms.stock.picking agregás un Many2many sale_ids
                if 'sale_ids' in record.env['tms.stock.picking']._fields:
                    vals['sale_ids'] = [(6, 0, sale_ids.ids)]

                # Opcional: si agregás transfer_ids en tms.stock.picking
                if 'transfer_ids' in record.env['tms.stock.picking']._fields:
                    vals['transfer_ids'] = [(6, 0, record._get_task_transfers().ids)]

                tms = record.env['tms.stock.picking'].create(vals)

            if tms:
                record.write({'tms_stock_picking_id': tms.id})
                tms_ids.append(tms.id)
            else:
                raise UserError(_("No se pudo crear el ruteo de inventario para la tarea %s") % record.name)

        if not internal:
            if len(tms_ids) == 1:
                return {
                    'name': "Ruteo de Inventario",
                    'type': 'ir.actions.act_window',
                    'res_model': 'tms.stock.picking',
                    'view_mode': 'form',
                    'res_id': tms_ids[0],
                }

            return {
                'name': "Ruteos de Inventario",
                'type': 'ir.actions.act_window',
                'res_model': 'tms.stock.picking',
                'view_mode': 'tree,form',
                'domain': [('id', 'in', tms_ids)],
            }
                
    # ACTION PARA ABRIR EL RUTEO TMS 
    def action_open_tms_stock_picking(self):
        self.ensure_one()
        if not self.tms_stock_picking_id:
            raise UserError(_("No hay un ruteo de inventario asociado a esta tarea."))
        return {
            'name': "Ruteo de Inventario",
            'type': 'ir.actions.act_window',
            'res_model': 'tms.stock.picking',
            'view_mode': 'form',
            'res_id': self.tms_stock_picking_id.id,
        }
        
    #ACTUALIZAR EL LOTE DE LAS LINEAS DE TAREA
    def action_update_task_lot(self):
        for record in self:
            for line in record.task_line_ids:
                line.get_lote_name()
                
    #ACTION PARA CANCELAR LA TAREA
    def action_cancel_task(self):
        for record in self:
            if record.state_preparation == 'undone' or record.state_preparation == 'cancel':
                raise ValidationError(_("Esta Tarea %s ya está deshecha o cancelada.") % record.name)
            if record.digip_state != 'no':
                raise ValidationError(_("Esta Tarea %s no se puede cancelar porque ya fue enviada a DIGIP. "
                                        "Debe anular en DIGIP primero.") % record.name)
            #Primero verifica las lineas
            for line in record.task_line_ids:
                if line.quantity == line.transfer_line_id.qty_demand:
                    #poner qty_demand en 0 para que no quede pendiente en la transferencia
                    line.sale_line_id.action_release_stock() #desreserva el stock en caso de que la línea ya haya sido reservada
                    line.transfer_line_id.write({'qty_demand': 0, 'qty_pending': 0, 'is_available': False})
                else:
                    #si la cantidad de la línea es menor a la demandada, se actualiza la cantidad demandada para que refleje la cancelación
                    new_qty_demand = line.transfer_line_id.qty_demand - line.quantity
                    line.transfer_line_id.write({'qty_demand': new_qty_demand})
                    line.sale_line_id.with_context(skip_wms_update=True).write({'product_uom_qty': line.sale_line_id.product_uom_qty - line.quantity})
                    domain = [('product_id', '=', line.product_id.id)]
                    if line.sale_line_id:
                        domain += [('sale_line_id', '=', line.sale_line_id.id)]
                    else:
                        domain += [('preselection_id', '=', line.preselection_line_id.preselection_id.id)]
                    stock_move_erp = self.env['stock.moves.erp'].search(domain, limit=1)
                    if stock_move_erp:
                        stock_move_erp.quantity -= line.quantity
                        stock_move_erp.quantity_compromising -= line.quantity
                            
                        if stock_move_erp.quantity_compromising == 0:
                            stock_move_erp.is_compromised = False
                        
            # PRIMERO QUITAMOS LAS LINEAS DE STOCK_MOVE_ERP PARA QUE NO QUEDEN MOVIMIENTOS DE STOCK PENDIENTES CON REFERENCIA A ESTA TAREA
            record.write({'state_preparation': 'cancel', 'digip_state': 'no'})
            #cancelar el ruteo de inventario asociado
            if record.tms_stock_picking_id:
                record.tms_stock_picking_id.write({'estado_despacho': 'void'})
            #Actualizar las cantidades pendientes en las líneas de transferencia para que reflejen la cancelación                
            transfer_lines = record.task_line_ids.mapped('transfer_line_id')
            transfer_lines.update_qty_pending_done_invoiced_batch()
            record._sync_sale_lines_wms_qtys()
            record._sync_purchase_lines_wms_qtys()
        return {
            'name': "Tarea cancelada", 
            'type': 'ir.actions.act_window',
            'res_model': 'wms.task',
            'view_mode': 'form',
            'res_id': self.id,
        }     
        
    def action_cancel_task_remitido(self):
        for record in self:
            if record.digip_state not in ('received', 'remitido'):
                raise ValidationError(_("Esta Tarea %s no se puede cancelar porque no ha sido recibida o remitida.") % record.name)
            if record.state_preparation == 'undone' or record.state_preparation == 'cancel':
                raise ValidationError(_("Esta Tarea %s ya está deshecha o cancelada.") % record.name)
            # Primero verifica las lineas
            for line in record.task_line_ids:
                stock_erp = self.env['stock.erp'].search([('product_id', '=', line.product_id.id)], limit=1)
                if line.quantity == line.transfer_line_id.qty_demand:
                    # poner qty_demand en 0 para que no quede pendiente en la transferencia
                    line.sale_line_id.action_release_stock()
                    if stock_erp:
                        stock_erp.write({'fisico_unidades': stock_erp.fisico_unidades + line.quantity_picked})
                    line.transfer_line_id.write({'qty_demand': 0, 'qty_pending': 0, 'is_available': False})
                else:
                    # si la cantidad de la línea es menor a la demandada, se actualiza la cantidad demandada para que refleje la cancelación
                    new_qty_demand = line.transfer_line_id.qty_demand - line.quantity
                    line.transfer_line_id.write({'qty_demand': new_qty_demand})
                    line.sale_line_id.with_context(skip_wms_update=True).write({'product_uom_qty': line.sale_line_id.product_uom_qty - line.quantity})
                    if stock_erp:
                        stock_erp.write({'fisico_unidades': stock_erp.fisico_unidades + line.quantity_picked})
                line._create_product_moves(stock_erp)
            # PRIMERO QUITAMOS LAS LINEAS DE STOCK_MOVE_ERP PARA QUE NO QUEDEN MOVIMIENTOS DE STOCK PENDIENTES CON REFERENCIA A ESTA TAREA
            record.write({'state_preparation': 'cancel', 'digip_state': 'no'})
            # cancelar el ruteo de inventario asociado
            if record.tms_stock_picking_id:
                record.tms_stock_picking_id.write({'estado_despacho': 'void'})
        

    def action_undo_task(self):
        for record in self:
            if record.digip_state != 'no':
                raise ValidationError(_("Esta Tarea %s no se puede deshacer porque ya fue enviada a DIGIP. Debe anular en DIGIP primero.") % record.name)
            
            if record.state_preparation == 'undone' or record.state_preparation == 'cancel':
                raise ValidationError(_("Esta Tarea %s ya está deshecha o cancelada.") % record.name)

            record.write({'state_preparation': 'undone'})
            if record.tms_stock_picking_id:
                record.tms_stock_picking_id.write({'estado_despacho': 'void'})

            #STOCK MOVE ERP 
            for line in record.task_line_ids:
                domain = [('product_id', '=', line.product_id.id)]
                if line.sale_line_id:
                    domain += [('sale_line_id', '=', line.sale_line_id.id)]
                else:
                    domain += [('preselection_id', '=', line.preselection_line_id.preselection_id.id)]
                stock_move_erp = self.env['stock.moves.erp'].search(domain, limit=1)
                if stock_move_erp:
                    stock_move_erp.write({'task_ids': [(3, record.id)]})
            record.mapped('task_line_ids.transfer_line_id').update_qty_pending_done_invoiced_batch()
            record._sync_sale_lines_wms_qtys()
            record._sync_purchase_lines_wms_qtys()

        return {
            'name': "Tarea anulada", 
            'type': 'ir.actions.act_window',
            'res_model': 'wms.task',
            'view_mode': 'form',
            'res_id': self.id,
        }

    def consume_stock(self):
        for record in self:
            if record.stock_consumed:
                continue

            for line in record.task_line_ids:
                qty = line.quantity_picked
                if not qty:
                    continue
                default_code = line.product_id.default_code
                if not default_code:
                    continue

                if not record.stock_consumed:
                    stock_erp = self.env['stock.erp'].search([
                        ('product_id.default_code', '=', default_code)
                    ], limit=1)
                    if stock_erp:
                        if stock_erp.fisico_unidades >= qty:
                            stock_erp.fisico_unidades -= qty
                        else:
                            stock_erp.fisico_unidades = 0

                        if stock_erp.comprometido_unidades >= qty:
                            stock_erp.comprometido_unidades -= qty
                        else:
                            stock_erp.comprometido_unidades = 0

                domain = [('product_id', '=', line.product_id.id)]
                if line.sale_line_id:
                    domain += [('sale_line_id', '=', line.sale_line_id.id)]
                else:
                    domain += [('preselection_id', '=', line.preselection_line_id.preselection_id.id)]
                stock_move_erp = self.env['stock.moves.erp'].search(domain, limit=1)

                if stock_move_erp:
                    stock_move_erp.quantity_delivered += qty
                    stock_move_erp.quantity_compromising -= qty

                    if stock_move_erp.quantity == stock_move_erp.quantity_delivered:
                        stock_move_erp.is_compromised = False

            record.stock_consumed = True

    def action_cancel_shipment_and_undone_digip(self):
        """ ANULAR ENVIO y DESHACER EN DIGIP """
        for record in self:
            if record.digip_state == 'sent':
                message = _(
                    "La Tarea %s fue anulada y deshecha en DIGIP."
                ) % record.name
                record.message_post(
                    body=message,
                    message_type='comment',
                    subtype_xmlid='mail.mt_note',
                )
                record['shared_route'] = 'no'
                record['digip_state'] = 'no'
                #cambiar la secuencia para que no se pierda el orden de las tareas
                record.action_undo_task()                
                record.restore_digip_sent()
            else:
                raise UserError('No puede anular un pedido remitido')

    def action_cancel_shipment_digip(self):
        """ ANULAR ENVIO A DIGIP """
        for record in self:
            if record.digip_state == 'sent':
                message = _(
                    "La Tarea %s fue anulada y se le asignara una nueva secuencia."
                ) % record.name
                record.message_post(body=message, message_type='comment', subtype_xmlid='mail.mt_note')
                record['shared_route'] = 'no'
                record['digip_state'] = 'no'
                record.assing_next_name()

                for line in record.task_line_ids:
                    domain = [('product_id', '=', line.product_id.id)]
                    if line.sale_line_id:
                        domain += [('sale_line_id', '=', line.sale_line_id.id)]
                    else:
                        domain += [('preselection_id', '=', line.preselection_line_id.preselection_id.id)]
                    stock_move_erp = self.env['stock.moves.erp'].search(domain, limit=1)
                    if stock_move_erp:
                        stock_move_erp.write({'task_ids': [(3, record.id)]})

                record.mapped('task_line_ids.transfer_line_id').update_qty_pending_done_invoiced_batch()
                record.restore_digip_sent()
            else:
                raise UserError('No puede anular un pedido remitido/recibido')

    def create_update_cliente(self):
        self.ensure_one()
        p = self.partner_id
        url = self.env['ir.config_parameter'].sudo().get_param('digipwms.url')
        headers = CaseInsensitiveDict()
        headers["X-API-KEY"] = self.env['ir.config_parameter'].sudo().get_param('digipwms.key')
        respGet = requests.get('%s/v1/Clientes/%s' % (url,'o'+str(p.id)), headers=headers)
        _logger.info(('---GET----cliente--->',respGet))
        if respGet.status_code not in [200,201] or respGet.content.strip() == b'null':
            new = {}
            new["Codigo"]= 'o' + str(p.id)
            new["Descripcion"]= p.name
            new["IdentificadorFiscal"]= p.vat
            new["Activo"]= p.active

            try:
                respPost = requests.post('%s/v1/Clientes' % url, headers=headers, json=new)
                _logger.info(('----POST----Cliente-->', respPost))
            except requests.exceptions.RequestException as e:
                _logger.info('Error al enviar la ubicación a Digip: %s' % str(e))
            _logger.info('Error de cliente ubicacion: %s - %s' % (respGet.status_code, respGet.text))
        return True

    def create_update_ubicacion(self):
        self.ensure_one()

        p = self.partner_address_id
        if not p:
            raise UserError(_("La tarea no tiene dirección/ubicación asignada."))

        codigo_cliente = 'o%s' % self.partner_id.id
        codigo_ubicacion = 'u%s' % p.id
        base_url = self.env['ir.config_parameter'].sudo().get_param('digipwms.url')
        api_key = self.env['ir.config_parameter'].sudo().get_param('digipwms.key')

        if not base_url:
            raise UserError(_("No está configurado el parámetro digipwms.url."))

        if not api_key:
            raise UserError(_("No está configurado el parámetro digipwms.key."))

        base_url = base_url.rstrip('/')
        headers = CaseInsensitiveDict()
        headers["X-API-KEY"] = api_key
        headers["Accept"] = "application/json"
        headers["Content-Type"] = "application/json"

        codigo_cliente_url = quote(str(codigo_cliente).strip(), safe='')
        codigo_ubicacion_url = quote(str(codigo_ubicacion).strip(), safe='')

        url_get = '%s/v1/Cliente/ClientesUbicaciones/%s' % (
            base_url,
            codigo_ubicacion_url,
        )
        try:
            resp_get = requests.get(
                url_get,
                headers=headers,
                timeout=30,
            )
        except requests.exceptions.RequestException as e:
            raise UserError(_("Error conectando con DigiP al consultar ubicación: %s") % e)

        if resp_get.status_code in (200, 201):
            return True

        new = {
            "Codigo": codigo_ubicacion,
            "Descripcion": p.name or self.partner_id.name or codigo_ubicacion,
            "Direccion": p.street or "",
            "Localidad": p.city or "",
            "Email": p.email or self.partner_id.email or "",
            "Activo": bool(p.active),
        }

        if p.street2:
            new["Direccion"] = "%s %s" % (new["Direccion"], p.street2)

        if p.state_id:
            new["Provincia"] = p.state_id.name

        url_post = '%s/v1/Cliente/%s/ClientesUbicaciones' % (base_url, codigo_cliente_url)
        try:
            resp_post = requests.post(
                url_post,
                headers=headers,
                json=new,
                timeout=30,
            )
        except requests.exceptions.RequestException as e:
            raise UserError(_("Error conectando con DigiP al crear ubicación: %s") % e)

        if resp_post.status_code not in (200, 201):
            raise UserError(_(
                "Error creando ubicación en DigiP.\n\n"
                "Status: %(status)s\n"
                "URL: %(url)s\n"
                "Cliente: %(cliente)s\n"
                "Ubicación: %(ubicacion)s\n"
                "Respuesta: %(body)s"
            ) % {
                "status": resp_post.status_code,
                "url": resp_post.url,
                "cliente": codigo_cliente,
                "ubicacion": codigo_ubicacion,
                "body": resp_post.text,
            })
        return True

    def create_update_proveedor(self):
        self.ensure_one()
        p = self.partner_id
        if not p:
            raise UserError(_("La tarea %s no tiene proveedor asignado.") % self.name)

        url = self.env['ir.config_parameter'].sudo().get_param('digipwms.url')
        headers = CaseInsensitiveDict()
        headers["X-API-KEY"] = self.env['ir.config_parameter'].sudo().get_param('digipwms.key')
        codigo = 'o%s' % p.id
        try:
            resp_get = requests.get('%s/v1/Proveedor/%s' % (url, codigo), headers=headers, timeout=30)
            if resp_get.status_code in (200, 201) and resp_get.content.strip() != b'null':
                return True

            new = {
                "Codigo": codigo,
                "Descripcion": p.name,
                "RequiereControlCiego": True,
                "Activo": bool(p.active),
            }
            resp_post = requests.post('%s/v1/Proveedor' % url, headers=headers, json=new, timeout=30)
        except requests.exceptions.RequestException as e:
            raise UserError(_("Error conectando con DigiP al sincronizar el proveedor: %s") % e)

        if resp_post.status_code not in (200, 201):
            raise UserError(_("Error creando proveedor %s en DigiP. Status: %s - Respuesta: %s") % (codigo, resp_post.status_code, resp_post.text))
        return True

    def action_update_declared_value(self):
        for record in self:
            declared_value = 0.0
            partner = record.partner_id
            partner_address_id = record.partner_address_id
            # Por defecto siempre limpiar el valor declarado
            record.declared_value = 0.0
            if not partner:
                continue

            carrier = partner_address_id.property_delivery_carrier_id
            # Si es Reparto Propio, no calcula valor declarado
            if carrier and carrier.name == 'Reparto Propio':
                continue

            # Sumar valor de líneas preparadas/recibidas
            for line in record.task_line_ids.filtered(lambda l: l.sale_line_id and l.quantity_picked > 0):
                sale_line = line.sale_line_id
                # Precio unitario con descuento aplicado
                line_declared_value = sale_line.price_unit * line.quantity_picked
                if sale_line.discount:
                    line_declared_value -= line_declared_value * (sale_line.discount / 100.0)
                declared_value += line_declared_value

            percentage = int(partner.float_split_value_percentage or 0.0)
            split_value = int(partner.float_split_value or 0.0)
            if percentage > 0:
                declared_value = declared_value * (percentage / 100.0)
            elif split_value > 0:
                declared_value = declared_value / split_value
            else:
                declared_value = 0.0

            record.declared_value = declared_value
            
    #---------------------------------------------
    #
    #   ACTION MERGE FACTURA Y REMITO
    #
    #----------------------------------------------           
    def action_create_invoice_from_selected_tasks(self):
        """
        Crea factura consolidada desde varias tareas seleccionadas.
        No modifica los métodos existentes de facturación individual/merge.
        """
        tasks = self
        tasks._validate_selected_tasks_for_consolidation(require_not_invoiced=True)

        sale_ids = tasks._get_selected_tasks_sales()
        tasks._validate_selected_tasks_sales(sale_ids)

        base_task = tasks[0]
        proportion_blanco, proportion_negro = base_task._get_invoice_proportions()

        company_blanca = base_task.company_id
        company_negra = self.env['res.company'].browse(1)

        invoices = self.env['account.move']

        if proportion_blanco > 0:
            invoice_blanca = tasks._create_selected_tasks_invoice_by_kind(
                sale_ids=sale_ids,
                company=company_blanca,
                invoice_kind='blanco',
                proportion_blanco=proportion_blanco,
                proportion_negro=proportion_negro,
            )
            invoices |= invoice_blanca

        if proportion_negro > 0:
            invoice_negra = tasks._create_selected_tasks_invoice_by_kind(
                sale_ids=sale_ids,
                company=company_negra,
                invoice_kind='negro',
                proportion_blanco=proportion_blanco,
                proportion_negro=proportion_negro,
            )
            invoices |= invoice_negra

        if not invoices:
            raise UserError(_("No hay cantidades preparadas para facturar."))

        tasks.write({'invoice_state': 'invoiced'})

        # Actualiza wms_qty_delivered / wms_qty_invoiced en sale.order.line
        tasks._sync_sale_lines_wms_qtys()
        body = "Se genero una Factura Consolidada"
        for task in tasks:
            task.message_post(
                body=body,
                message_type='comment',
                subtype_xmlid='mail.mt_note',
            )

        if len(invoices) == 1:
            return {
                'type': 'ir.actions.act_window',
                'name': _('Factura consolidada'),
                'res_model': 'account.move',
                'view_mode': 'form',
                'views': [(False, 'form')],
                'res_id': invoices.id,
                'target': 'current',
            }

        return {
            'type': 'ir.actions.act_window',
            'name': _('Facturas consolidadas'),
            'res_model': 'account.move',
            'view_mode': 'tree,form',
            'views': [(False, 'tree'), (False, 'form')],
            'domain': [('id', 'in', invoices.ids)],
            'target': 'current',
        }


    def _validate_selected_tasks_for_consolidation(self, require_not_invoiced=False):
        tasks = self

        if not tasks:
            raise UserError(_("Debe seleccionar al menos una tarea."))

        # Todas deben estar remitidas.
        not_remitido = tasks.filtered(lambda t: t.digip_state not in ('remitido', 'received', 'completed'))
        if not_remitido:
            raise UserError(_(
                "Todas las tareas deben estar remitidas.\n"
                "No remitidas:\n%s"
            ) % "\n".join(not_remitido.mapped('name')))

        bad_state = tasks.filtered(lambda t: t.state_preparation in ('cancel', 'undone'))
        if bad_state:
            raise UserError(_(
                "No se pueden consolidar tareas canceladas o deshechas:\n%s"
            ) % "\n".join(bad_state.mapped('name')))

        if require_not_invoiced:
            already_invoiced = tasks.filtered(lambda t: t.invoice_state == 'invoiced')
            if already_invoiced:
                raise UserError(_(
                    "Estas tareas ya están facturadas:\n%s"
                ) % "\n".join(already_invoiced.mapped('name')))

        tasks._validate_same_task_field(
            field_name='partner_id',
            error_message=_("Todas las tareas deben tener el mismo cliente."),
            required=True,
        )

        tasks._validate_same_task_field(
            field_name='company_id',
            error_message=_("Todas las tareas deben tener la misma compañía."),
            required=True,
        )

        tasks._validate_same_task_field(
            field_name='invoicing_type',
            error_message=_("Todas las tareas deben tener el mismo tipo de facturación."),
            required=True,
        )

        # Recomendado para remito/ruteo.
        tasks._validate_same_task_field(
            field_name='carrier_id',
            error_message=_("Todas las tareas deben tener el mismo transporte."),
            required=False,
        )

        return True
        


    def _validate_same_task_field(self, field_name, error_message, required=True):
        values = set()

        for task in self:
            value = task[field_name]

            if hasattr(value, 'id'):
                values.add(value.id or False)
            else:
                values.add(value or False)

        if len(values) != 1:
            detail = self._get_task_field_detail(field_name)
            raise UserError("%s\n\n%s" % (error_message, detail))

        if required and False in values:
            detail = self._get_task_field_detail(field_name)
            raise UserError("%s\n\n%s" % (error_message, detail))


    def _get_task_field_detail(self, field_name):
        detail = []

        for task in self:
            value = task[field_name]

            if hasattr(value, 'display_name'):
                value_name = value.display_name or "Sin valor"
            else:
                value_name = value or "Sin valor"

            detail.append("%s / %s: %s" % (task.name, field_name, value_name))

        return "\n".join(detail)


    def _get_selected_tasks_sales(self):
        """
        Ventas vinculadas a las líneas de tarea seleccionadas.
        Es mejor salir desde task_line.sale_line_id.order_id,
        porque sirve tanto para tarea normal como mergeada.
        """
        sales = self.mapped('task_line_ids.sale_line_id.order_id')
        return sales.filtered(lambda s: s)


    def _validate_selected_tasks_sales(self, sale_ids):
        if not sale_ids:
            raise UserError(_("Las tareas seleccionadas no tienen líneas vinculadas a pedidos de venta."))

        if len(set(sale_ids.mapped('partner_invoice_id').ids)) != 1:
            raise UserError(_("No se puede consolidar porque los pedidos tienen distinto cliente de facturación."))

        if len(set(sale_ids.mapped('partner_shipping_id').ids)) != 1:
            raise UserError(_("No se puede consolidar porque los pedidos tienen distinta dirección de entrega."))

        if len(set(sale_ids.mapped('payment_term_id').ids)) != 1:
            raise UserError(_("No se puede consolidar porque los pedidos tienen distinto plazo de pago."))

        if len(set(sale_ids.mapped('pricelist_id').ids)) != 1:
            raise UserError(_("No se puede consolidar porque los pedidos tienen distinta lista de precios."))

        if len(set(sale_ids.mapped('currency_id').ids)) != 1:
            raise UserError(_("No se puede consolidar porque los pedidos tienen distinta moneda."))

        return True

    def _create_selected_tasks_invoice_by_kind(
        self,
        sale_ids,
        company,
        invoice_kind,
        proportion_blanco,
        proportion_negro,
    ):
        tasks = self
        base_task = tasks[0]
        base_sale = sale_ids[0]

        invoice_lines = []
        sequence = 1

        task_lines = tasks.mapped('task_line_ids').filtered(
            lambda line:
                line.sale_line_id
                and line.quantity_picked > 0
        )

        for line in task_lines:
            qty_total = int(line.quantity_picked or 0)
            if qty_total <= 0:
                continue

            qty_blanco = int(math.floor(qty_total * proportion_blanco))
            qty_negro = qty_total - qty_blanco

            qty = qty_blanco if invoice_kind == 'blanco' else qty_negro

            if qty <= 0:
                continue

            vals_line = line.sale_line_id._prepare_invoice_line(sequence=sequence)

            vals_line.update({
                'quantity': qty,
                'company_id': company.id,
            })

            if invoice_kind == 'blanco':
                taxes = line.sale_line_id.tax_id
                vals_line['tax_ids'] = [(6, 0, taxes.ids)] if taxes else False
            else:
                vals_line['tax_ids'] = False

                # Misma regla que ya usás:
                # TIPO 3 mantiene precio.
                # TIPO 2 y TIPO 4 precio + IVA.
                if base_task.invoicing_type != 'TIPO 3':
                    vals_line['price_unit'] = vals_line.get('price_unit', 0.0) * 1.21

            invoice_lines.append((0, 0, vals_line))
            sequence += 1

        if not invoice_lines:
            return self.env['account.move']

        invoice_origin = ", ".join(sale_ids.mapped('name'))
        wms_code = ", ".join(tasks.mapped('name'))

        vals = base_sale._prepare_invoice()

        vals.update({
            'move_type': 'out_invoice',
            'company_id': company.id,
            'invoice_origin': invoice_origin,
            'invoice_user_id': base_sale.user_id.id,
            'invoice_payment_term_id': base_sale.payment_term_id.id,
            'fiscal_position_id': base_sale.fiscal_position_id.id if base_sale.fiscal_position_id else False,
            'currency_id': base_sale.currency_id.id,
            'partner_id': base_sale.partner_invoice_id.id,
            'partner_shipping_id': base_sale.partner_shipping_id.id,
            'invoice_line_ids': invoice_lines,
            'partner_bank_id': False,
            'narration': base_task._stract_note_sales(),
        })

        if 'wms_code' in self.env['account.move']._fields:
            vals['wms_code'] = wms_code[:250]

        # Como task_id es Many2one, dejamos la primera tarea como principal.
        if 'task_id' in self.env['account.move']._fields:
            vals['task_id'] = base_task.id
        
        if 'task_ids' in self.env['account.move']._fields:
            vals['task_ids'] = [(6, 0, tasks.ids)]

        # Si tenés o agregás un Many2many en account.move, lo completa.
        # Campo sugerido: wms_task_ids = fields.Many2many('wms.task', ...)
        if 'wms_task_ids' in self.env['account.move']._fields:
            vals['wms_task_ids'] = [(6, 0, tasks.ids)]

        if 'is_merge' in self.env['account.move']._fields:
            vals['is_merge'] = True

        if 'sale_ids' in self.env['account.move']._fields:
            vals['sale_ids'] = [(6, 0, sale_ids.ids)]

        if 'pricelist_id' in self.env['account.move']._fields:
            vals['pricelist_id'] = base_sale.pricelist_id.id

        if 'special_price' in self.env['account.move']._fields:
            vals['special_price'] = getattr(base_sale, 'special_price', False)

        journal = base_task._get_merge_invoice_journal(company, invoice_kind)
        vals['journal_id'] = journal.id

        return self.env['account.move'].with_company(company).create(vals)
    


    def _prepare_selected_tasks_remito_data(self, company_id, proportion=1.0, remito_type=False):
        tasks = self
        base_task = tasks[0]
        partner = base_task.partner_id
        partner_shipping = base_task.partner_address_id
        date = fields.Date.context_today(self)
        date = date.strftime('%d-%m-%Y') if hasattr(date, 'strftime') else str(date)

        if partner.type == 'contact':
            partner_name = partner.name or ''
        else:
            partner_name = partner.parent_id.name or partner.name or ''

        partner_name = partner_name[:45]

        if remito_type == 'b':
            partner_name = "%s*" % partner_name

        lines = tasks._get_selected_tasks_grouped_lines_for_remito(
            proportion=proportion,
            remito_type=remito_type,
        )

        total_bultos = sum(line.get('bultos', 0.0) for line in lines)
        total_unidades = sum(line.get('unidades', 0.0) for line in lines)
        sale_ids = tasks._get_selected_tasks_sales()
        client_location = "%s, %s" % (partner_shipping.city or '', partner_shipping.state_id.name or '')

        return {
            'date': date,
            'client': {
                'name': partner_name,
                'address': (partner_shipping.street or '')[:54],
                'location': client_location[:54],
                'cuit': partner.vat or '',
                'iva': partner.l10n_ar_afip_responsibility_type_id.name if partner.l10n_ar_afip_responsibility_type_id else '',
            },
            'origin': ", ".join(sale_ids.mapped('name')) or ", ".join(tasks.mapped('origin')),
            'task_name': ", ".join(tasks.mapped('name'))[:60],
            'destination': {
                'name': "%s" % (partner_shipping.property_delivery_carrier_id.name or ''),
                'address': "%s" % (partner_shipping.property_delivery_carrier_id.address or ''),
            },
            'line_lines': lines,
            'total_bultos': total_bultos,
            'total_units': total_unidades,
            'total_value': sum(tasks.mapped('declared_value')),
            'company_name': company_id.name,
        }


    def _get_selected_tasks_grouped_lines_for_remito(self, proportion=1.0, remito_type=False):
        grouped = {}
        for line in self.mapped('task_line_ids'):
            if not line.product_id:
                continue

            qty = line.quantity_picked or 0
            if qty <= 0:
                continue

            qty = qty * proportion
            if remito_type and qty % 1 != 0:
                if remito_type == 'a':
                    qty = math.floor(qty)
                elif remito_type == 'b':
                    qty = math.ceil(qty)

            if qty <= 0:
                continue

            code = line.product_id.default_code or ''
            description = line.product_id.name or ''
            lot = line.lot or ''
            key = (code, description, lot)
            if key not in grouped:
                grouped[key] = {
                    'code': code,
                    'description': description[:55],
                    'nombre': ("[%s] %s" % (code, description))[:60],
                    'lote': lot,
                    'unidades': 0,
                    'bultos': 0.0,
                }

            grouped[key]['unidades'] += qty
            uxb = line.transfer_line_id.uxb if line.transfer_line_id else 0
            if uxb:
                grouped[key]['bultos'] += qty / float(uxb)
            else:
                grouped[key]['bultos'] += 1
        return list(grouped.values())

    def _build_selected_tasks_remito_pdf(self, remito):
        config_param = self.env['ir.config_parameter']
        rcoords = self[0].get_new_remito_coords()
        left = int(config_param.sudo().get_param('remito_margen_left'))
        right = int(config_param.sudo().get_param('remito_margen_right'))
        top = int(config_param.sudo().get_param('remito_margen_top'))
        bottom = int(config_param.sudo().get_param('remito_margen_bottom'))
        buffer = BytesIO()
        c = canvas.Canvas(buffer, pagesize=A4)

        def draw_header():
            c.setLineWidth(1)
            container_x = int(config_param.sudo().get_param('container_x'))
            container_y = int(config_param.sudo().get_param('container_y'))
            container_width = right - left
            container_height = int(config_param.sudo().get_param('container_h'))
            c.roundRect(container_x, container_y, container_width, container_height, radius=10)
            c.setFont("Helvetica-Bold", 13)
            c.drawString(rcoords['fecha_x'], rcoords['fecha_y'], "FECHA: " + (remito.get('date', "")))
            c.setFont("Helvetica", 10)
            c.drawString(rcoords['cliente_x'], rcoords['cliente_y'], "Cliente: %s" % remito['client']['name'])
            c.drawString(rcoords['direccion_x'], rcoords['direccion_y'], "Dirección: %s" % remito['client']['address'])
            c.drawString(rcoords['localidad_x'], rcoords['localidad_y'], "Localidad: %s" % remito['client']['location'])
            c.drawString(rcoords['iva_x'], rcoords['iva_y'], "IVA: %s" % remito['client']['iva'])
            c.drawString(rcoords['cuit_x'], rcoords['cuit_y'], "CUIT: %s" % remito['client']['cuit'])
            c.drawString(rcoords['transporte_x'], rcoords['transporte_y'], "Transporte: %s" % remito['destination']['name'])
            c.drawString(rcoords['transporte2_x'], rcoords['transporte2_y'], "%s" % remito['destination']['address'])
            c.drawString(rcoords['pedido_x'], rcoords['pedido_y'], "Pedido: %s" % remito['origin'][:80])
            c.drawString(rcoords['transferencia_x'], rcoords['transferencia_y'], "Tareas: %s" % remito['task_name'])

        def draw_table_headers():
            tabla_top = top
            tabla_left = left
            tabla_right = right
            tabla_bottom = bottom
            col_bultos = left + 10
            col_codigo = left + 55
            col_producto = left + 100
            col_lote = left + 380
            col_unidades = right - 50

            c.setLineWidth(1)
            c.roundRect(tabla_left, tabla_bottom, tabla_right - tabla_left, tabla_top - tabla_bottom, radius=10)
            c.line(col_codigo - 10, tabla_top, col_codigo - 10, tabla_bottom)
            c.line(col_producto - 9, tabla_top, col_producto - 10, tabla_bottom)
            c.line(col_lote, tabla_top, col_lote, tabla_bottom)
            c.line(col_unidades, tabla_top, col_unidades, tabla_bottom)
            c.setFont("Helvetica-Bold", 9)
            c.drawString(col_bultos - 1, tabla_top - 15, "Bultos")
            c.drawString(col_codigo - 1, tabla_top - 15, "Código")
            c.drawString(col_producto, tabla_top - 15, "Descripción")
            c.drawString(col_lote + 10, tabla_top - 15, "Despacho")
            c.drawString(col_unidades + 5, tabla_top - 15, "Unidades")
            c.line(tabla_left, tabla_top - 20, tabla_right, tabla_top - 20)

            return tabla_top, tabla_left, tabla_right, tabla_bottom, col_bultos, col_codigo, col_producto, col_lote, col_unidades

        def draw_footer():
            c.setFont("Helvetica-Bold", 10)
            c.drawString(left, bottom - 20, "Cantidad de Bultos: %.2f" % remito.get('total_bultos', 0))
            c.drawString(left + 200, bottom - 20, "Cantidad UXB: %.2f" % remito.get('total_units', 0))
            if remito.get('total_value'):
                c.drawString(right - 120, bottom - 20, "Total: $ %s" % "{:,.2f}".format(remito['total_value']))

        max_rows_per_page = 32
        row_height = 13
        line_lines = remito['line_lines']
        num_lines = len(line_lines)
        line_idx = 0

        while line_idx < num_lines:
            draw_header()
            tabla_top, tabla_left, tabla_right, tabla_bottom, col_bultos, col_codigo, col_producto, col_lote, col_unidades = draw_table_headers()
            y = tabla_top - 35
            for row in range(max_rows_per_page):
                if line_idx >= num_lines or y < tabla_bottom + row_height:
                    break

                linea = line_lines[line_idx]
                c.setFont("Helvetica", 8)
                c.drawString(col_bultos + 1, y, "%.2f" % linea['bultos'])
                c.drawString(col_codigo, y, linea['code'] or '')
                c.drawString(col_producto, y, linea['description'] or '')
                c.drawString(col_lote + 10, y, linea['lote'] or '')
                c.drawRightString(col_unidades + 35, y, "%s" % int(linea['unidades']))
                y -= row_height
                line_idx += 1

            draw_footer()
            if line_idx < num_lines:
                c.showPage()

        c.save()
        pdf = buffer.getvalue()
        buffer.close()
        return pdf
    
    def action_print_consolidated_remito_selected_tasks(self):
        """
        Abre un remito consolidado inline en navegador para las tareas seleccionadas.
        """
        if not self:
            raise UserError(_("Debe seleccionar al menos una tarea."))

        self._validate_selected_tasks_for_consolidation(require_not_invoiced=False)
        for task in self:
            #validar la tarea que tenga date_done, task_line_ids.lot y invoicing_type para generar el remito
            if not task.date_done:
                raise UserError(_("La tarea debe tener una fecha de finalización para generar el remito."))
            if not task.invoicing_type:
                raise UserError(_("La tarea debe tener un tipo de facturación para generar el remito."))
            if task.digip_state == 'received':
                task.send_remitido()
                task.digip_state = 'remitido'

        task_ids = ",".join(str(task_id) for task_id in self.ids)

        return {
            'type': 'ir.actions.act_url',
            'url': '/nremito/consolidado?task_ids=%s' % task_ids,
            'target': 'new',
        }


    ####################
    #  FORCED VERSION  #
    ####################

    def action_create_invoice_from_selected_tasks_forced(self):
        """
        Crea factura consolidada desde varias tareas seleccionadas.
        No modifica los métodos existentes de facturación individual/merge.
        """
        tasks = self
        tasks._validate_selected_tasks_for_consolidation_forced(require_not_invoiced=True)

        sale_ids = tasks._get_selected_tasks_sales()
        tasks._validate_selected_tasks_sales(sale_ids)

        base_task = tasks[0]
        proportion_blanco, proportion_negro = base_task._get_invoice_proportions()

        company_blanca = base_task.company_id
        company_negra = self.env['res.company'].browse(1)

        invoices = self.env['account.move']

        if proportion_blanco > 0:
            invoice_blanca = tasks._create_selected_tasks_invoice_by_kind_forced(
                sale_ids=sale_ids,
                company=company_blanca,
                invoice_kind='blanco',
                proportion_blanco=proportion_blanco,
                proportion_negro=proportion_negro,
            )
            invoices |= invoice_blanca

        if proportion_negro > 0:
            invoice_negra = tasks._create_selected_tasks_invoice_by_kind_forced(
                sale_ids=sale_ids,
                company=company_negra,
                invoice_kind='negro',
                proportion_blanco=proportion_blanco,
                proportion_negro=proportion_negro,
            )
            invoices |= invoice_negra

        if not invoices:
            raise UserError(_("No hay cantidades preparadas para facturar."))

        tasks.write({'invoice_state': 'invoiced'})

        # Actualiza wms_qty_delivered / wms_qty_invoiced en sale.order.line
        tasks._sync_sale_lines_wms_qtys()
        body = "Se genero una Factura Consolidada"
        for task in tasks:
            task.message_post(
                body=body,
                message_type='comment',
                subtype_xmlid='mail.mt_note',
            )

        if len(invoices) == 1:
            return {
                'type': 'ir.actions.act_window',
                'name': _('Factura consolidada'),
                'res_model': 'account.move',
                'view_mode': 'form',
                'views': [(False, 'form')],
                'res_id': invoices.id,
                'target': 'current',
            }

        return {
            'type': 'ir.actions.act_window',
            'name': _('Facturas consolidadas'),
            'res_model': 'account.move',
            'view_mode': 'tree,form',
            'views': [(False, 'tree'), (False, 'form')],
            'domain': [('id', 'in', invoices.ids)],
            'target': 'current',
        }
    


    def _create_selected_tasks_invoice_by_kind_forced(
        self,
        sale_ids,
        company,
        invoice_kind,
        proportion_blanco,
        proportion_negro,
    ):
        tasks = self
        base_task = tasks[0]
        base_sale = sale_ids[0]

        invoice_lines = []
        sequence = 1

        task_lines = tasks.mapped('task_line_ids').filtered(
            lambda line:
                line.sale_line_id
                and line.quantity > 0
        )

        for line in task_lines:
            qty_total = int(line.quantity or 0)
            if qty_total <= 0:
                continue

            qty_blanco = int(math.floor(qty_total * proportion_blanco))
            qty_negro = qty_total - qty_blanco

            qty = qty_blanco if invoice_kind == 'blanco' else qty_negro

            if qty <= 0:
                continue

            vals_line = line.sale_line_id._prepare_invoice_line(sequence=sequence)

            vals_line.update({
                'quantity': qty,
                'company_id': company.id,
            })

            if invoice_kind == 'blanco':
                taxes = line.sale_line_id.tax_id
                vals_line['tax_ids'] = [(6, 0, taxes.ids)] if taxes else False
            else:
                vals_line['tax_ids'] = False

                # Misma regla que ya usás:
                # TIPO 3 mantiene precio.
                # TIPO 2 y TIPO 4 precio + IVA.
                if base_task.invoicing_type != 'TIPO 3':
                    vals_line['price_unit'] = vals_line.get('price_unit', 0.0) * 1.21

            invoice_lines.append((0, 0, vals_line))
            sequence += 1

        if not invoice_lines:
            return self.env['account.move']

        invoice_origin = ", ".join(sale_ids.mapped('name'))
        wms_code = ", ".join(tasks.mapped('name'))

        vals = base_sale._prepare_invoice()

        vals.update({
            'move_type': 'out_invoice',
            'company_id': company.id,
            'invoice_origin': invoice_origin,
            'invoice_user_id': base_sale.user_id.id,
            'invoice_payment_term_id': base_sale.payment_term_id.id,
            'fiscal_position_id': base_sale.fiscal_position_id.id if base_sale.fiscal_position_id else False,
            'currency_id': base_sale.currency_id.id,
            'partner_id': base_sale.partner_invoice_id.id,
            'partner_shipping_id': base_sale.partner_shipping_id.id,
            'invoice_line_ids': invoice_lines,
            'partner_bank_id': False,
        })

        if 'wms_code' in self.env['account.move']._fields:
            vals['wms_code'] = wms_code[:250]

        # Como task_id es Many2one, dejamos la primera tarea como principal.
        if 'task_id' in self.env['account.move']._fields:
            vals['task_id'] = base_task.id
        
        if 'task_ids' in self.env['account.move']._fields:
            vals['task_ids'] = [(6, 0, tasks.ids)]

        # Si tenés o agregás un Many2many en account.move, lo completa.
        # Campo sugerido: wms_task_ids = fields.Many2many('wms.task', ...)
        if 'wms_task_ids' in self.env['account.move']._fields:
            vals['wms_task_ids'] = [(6, 0, tasks.ids)]

        if 'is_merge' in self.env['account.move']._fields:
            vals['is_merge'] = True

        if 'sale_ids' in self.env['account.move']._fields:
            vals['sale_ids'] = [(6, 0, sale_ids.ids)]

        if 'pricelist_id' in self.env['account.move']._fields:
            vals['pricelist_id'] = base_sale.pricelist_id.id

        if 'special_price' in self.env['account.move']._fields:
            vals['special_price'] = getattr(base_sale, 'special_price', False)

        journal = base_task._get_merge_invoice_journal(company, invoice_kind)
        vals['journal_id'] = journal.id

        return self.env['account.move'].with_company(company).create(vals)
    

    def _validate_selected_tasks_for_consolidation_forced(self, require_not_invoiced=False):
        tasks = self

        if not tasks:
            raise UserError(_("Debe seleccionar al menos una tarea."))


        bad_state = tasks.filtered(lambda t: t.state_preparation in ('cancel', 'undone'))
        if bad_state:
            raise UserError(_(
                "No se pueden consolidar tareas canceladas o deshechas:\n%s"
            ) % "\n".join(bad_state.mapped('name')))

        if require_not_invoiced:
            already_invoiced = tasks.filtered(lambda t: t.invoice_state == 'invoiced')
            if already_invoiced:
                raise UserError(_(
                    "Estas tareas ya están facturadas:\n%s"
                ) % "\n".join(already_invoiced.mapped('name')))

        tasks._validate_same_task_field(
            field_name='partner_id',
            error_message=_("Todas las tareas deben tener el mismo cliente."),
            required=True,
        )

        tasks._validate_same_task_field(
            field_name='company_id',
            error_message=_("Todas las tareas deben tener la misma compañía."),
            required=True,
        )

        tasks._validate_same_task_field(
            field_name='invoicing_type',
            error_message=_("Todas las tareas deben tener el mismo tipo de facturación."),
            required=True,
        )

        # Recomendado para remito/ruteo.
        tasks._validate_same_task_field(
            field_name='carrier_id',
            error_message=_("Todas las tareas deben tener el mismo transporte."),
            required=False,
        )
        return True
    
    def action_task_received_manual(self):
        for record in self:
            date_done = fields.Datetime.now()
            lines = record.task_line_ids
            if not lines:
                raise UserError(_("La tarea %s no tiene líneas para recibir.") % record.name)

            for line in lines:
                if line.quantity_picked > line.quantity:
                    raise UserError(_(
                        "En %(prod)s la cantidad pickeada (%(picked)s) supera la demanda (%(demand)s)."
                    ) % {
                        'prod': line.product_id.display_name,
                        'picked': line.quantity_picked,
                        'demand': line.quantity,
                    })

            #SI EL USUARIO YA CARGÓ CANTIDADES A MANO SE RESPETAN Y LA RECEPCIÓN QUEDA
            #PARCIAL. SI NO CARGÓ NADA, SE RECIBE TODO LO PEDIDO.
            preloaded = any(l.quantity_picked or l.quantity_controlled for l in lines)
            if not preloaded:
                for line in lines:
                    line.write({
                        'quantity_controlled': line.quantity,
                        'quantity_picked': line.quantity,
                    })
            else:
                #SI SOLO CARGARON PICKEADO, SE ASUME CONTROLADO = PICKEADO
                for line in lines.filtered(lambda l: l.quantity_picked and not l.quantity_controlled):
                    line.quantity_controlled = line.quantity_picked

            record.write({
                'digip_state': 'received',
                'date_done': date_done,
                'state_preparation': 'received',
            })
            record.receive_supplies_stock()
            record.mapped('task_line_ids.transfer_line_id') \
                .update_qty_pending_done_invoiced_batch()
            record._sync_purchase_lines_wms_qtys()
            record._post_manual_reception_note()

    def _post_manual_reception_note(self):
        """Deja registro en el chatter de si la recepción manual fue total o parcial."""
        self.ensure_one()
        pending = [
            (line.product_id.display_name, line.quantity - line.quantity_picked)
            for line in self.task_line_ids
            if line.quantity_picked < line.quantity
        ]

        if not pending:
            self.message_post(body=_("Recepción manual completa."))
            return

        detalle = "<br/>".join(
            _("%(prod)s: pendiente %(qty)s") % {'prod': prod, 'qty': qty}
            for prod, qty in pending
        )
        self.message_post(body=_(
            "Recepción manual <b>parcial</b>. Quedó pendiente:<br/>%s"
        ) % detalle)

    def receive_supplies_stock(self):
        """
            Ingresa a stock.purchase lo efectivamente recibido.
            Solo aplica a la compra local (transferencia 'incoming'). Los
            contenedores de compra china también son tareas de recepción,
            pero no mueven stock de insumos.
            Idempotente: el flag stock_purchase_received evita sumar dos veces.
        """
        for record in self:
            if record.type != 'reception' or record.stock_purchase_received:
                continue

            if record.operation_type != 'incoming':
                continue

            lines = record.task_line_ids
            if not lines:
                continue

            purchase = record.transfer_id.purchase_id
            for line in lines:
                qty = line.quantity_picked or 0
                if qty <= 0:
                    continue
                stock = self.env['stock.purchase']._get_or_create(line.product_id)
                stock.apply_move(
                    quantity=qty,
                    move_type='income',
                    reason='purchase',
                    origin=record.origin or record.name,
                    task_id=record.id,
                    purchase_id=purchase.id or False,
                    partner_id=record.partner_id.id or False,
                )
            record.stock_purchase_received = True
        return True

class WMSTaskLine(models.Model):
    _name = 'wms.task.line'

    name = fields.Char()
    task_id = fields.Many2one(string="Tarea", comodel_name="wms.task")
    transfer_line_id = fields.Many2one(string="Línea de Transferencia", comodel_name="wms.transfer.line")
    sale_line_id = fields.Many2one(string="Línea de Pedido de Venta", comodel_name="sale.order.line")
    purchase_line_id = fields.Many2one(string="Línea de Pedido de Compra", comodel_name="purchase.order.line", index=True)
    preselection_line_id = fields.Many2one(string="Línea de Preselección", comodel_name="wms.preselection.line")
    product_id = fields.Many2one(string="Producto", comodel_name="product.product", index=True)
    bultos = fields.Float(string="Bultos", compute="_compute_bultos", store=True)
    uxb = fields.Integer(string="UxB")
    quantity = fields.Integer(string="Demanda")
    quantity_picked = fields.Integer(string="Cantidad pickeada")
    quantity_controlled = fields.Integer(string="Cantidad Controlada")
    lot = fields.Char(string="Lote")

    is_broken = fields.Boolean(string="¿Está roto?")
    has_pending = fields.Boolean(string="Tiene pendiente", compute="_compute_has_pending", store=True, default=False)
    category_producto_id = fields.Many2one(
        'product.category',
        string='Categoría Padre',
        compute='_compute_category_producto_id',
        store=True
    )

    task_digip_state = fields.Selection(string="Estado Digip Tarea", related='task_id.digip_state', store=True)
    task_partner_id = fields.Many2one(string="Cliente de Tarea", related='task_id.partner_id', store=True)
    transfer_id = fields.Many2one(string="Transferencia", related='transfer_line_id.transfer_id', store=True)
    
    @api.depends('quantity', 'uxb')
    def _compute_bultos(self):
        for record in self:
            if record.uxb and record.uxb > 0:
                record.bultos = record.quantity / record.uxb
            else:
                record.bultos = 0

    @api.depends('product_id', 'product_id.categ_id', 'product_id.categ_id.parent_id')
    def _compute_category_producto_id(self):
        for rec in self:
            categ = rec.product_id.categ_id
            while categ and categ.parent_id:
                categ = categ.parent_id
            rec.category_producto_id = categ.id or False

    @api.depends('quantity_picked')
    def _compute_has_pending(self):
        for record in self:
            if record.quantity_picked < record.quantity:
                record.has_pending = True
            else:
                record.has_pending = False
                
    #agregar el lote que corresponde a la linea de tarea
    @api.depends('product_id')
    def get_lote_name(self):
        for record in self:
            if record.product_id:
                lot = self.env['wms.product.lot'].search([('product_id', '=', record.product_id.id)], order='date desc', limit=1)
                if lot:
                    record.lot = lot.lot_name
                else:
                    lot = self.env['stock.move.line'].search([('product_id', '=', record.product_id.id), ('lot_id', '!=', False)], order='date desc', limit=1)
                    if lot:
                        record.lot = lot.lot_id.name
                    else:
                        #buscar por default_code pporque hay codigos repetidos pero estan ejemplo 123 a 123-1, 123-2, entonces busca el que tenga el default_code igual al product_id.default_code
                        default_code = record.product_id.default_code.split('-')[0]
                        lot = self.env['wms.product.lot'].search([('product_id.default_code', '=', default_code)], order='date desc', limit=1)
                        if lot:
                            record.lot = lot.lot_name
                    
    def write(self, vals):
        if 'product_id' in vals:
            raise ValidationError(_(
                "No puede modificar el producto de una línea de tarea ya registrada. "
                "Debe eliminar la línea y crear una nueva."
            ))
            
        res = super().write(vals)
        if 'quantity' in vals and not self.env.context.get('skip_wms_recalc'):
            transfer_lines = self.mapped('transfer_line_id')
            if transfer_lines:
                transfer_lines.update_qty_pending_done_invoiced_batch()

        if 'quantity' in vals:
            self.env['stock.erp'].recompute_enviado_digip_by_products(
                self.mapped('product_id')
            )
        return res
    
    def unlink(self):
        skip_wms_recalc = self.env.context.get('skip_wms_recalc')
        transfer_lines = self.mapped('transfer_line_id')
        #Se guardan antes: después del unlink self queda vacío.
        released_products = self.mapped('product_id')
        affected_moves = self.env['stock.moves.erp']
        for line in self:
            affected_moves |= line._get_stock_move_erp()
        # Guardar los datos antes de eliminar las líneas
        stock_to_restore = {}
        if not skip_wms_recalc:
            for line in self:
                if line.task_id.digip_state in ('remitido', 'received', 'completed'):
                    product_id = line.product_id.id
                    quantity = line.quantity
                    stock_to_restore[product_id] = (stock_to_restore.get(product_id, 0.0) + quantity)
                    #actualizar la linea de stock move erp
                    domain = [('product_id', '=', product_id)]
                    if line.sale_line_id:
                        domain.append(('sale_line_id', '=', line.sale_line_id.id))
                    elif line.preselection_line_id:
                        domain.append(('preselection_line_id', '=', line.preselection_line_id.id))
                    
                    if domain and len(domain) > 1: 
                        stock_move_erp = self.env['stock.moves.erp'].search(domain, limit=1)
                        if stock_move_erp:
                            stock_move_erp.write({
                                'quantity_compromising': stock_move_erp.quantity_compromising + quantity,
                                'quantity_delivered': stock_move_erp.quantity_delivered - quantity,
                                'task_ids': [(3, line.task_id.id)],
                            })
                    #crear el product.moves 
                    stock_erp = self.env['stock.erp'].search([('product_id', '=', product_id)], limit=1)
                    if stock_erp:
                        line._create_product_moves(stock_erp)
                    #agregar mensaje de chatter en tarea
                    message = _(
                        "Se elimino el producto [%s] y se devolvio el stock, la cantidad de %s. de una Tarea ya remitida."
                    ) % (line.product_id.default_code, quantity)
                    
                    line.task_id.message_post(
                        body=message,
                        message_type='comment',
                        subtype_xmlid='mail.mt_note',
                    )
        res = super().unlink()
        # Restaurar stock después de eliminar
        if stock_to_restore:
            stock_records = self.env['stock.erp'].search([('product_id', 'in', list(stock_to_restore.keys()))])
            stock_by_product = {
                stock.product_id.id: stock
                for stock in stock_records
            }
            for product_id, quantity in stock_to_restore.items():
                stock_erp = stock_by_product.get(product_id)
                if stock_erp:
                    stock_erp.write({
                        'fisico_unidades': stock_erp.fisico_unidades + quantity,
                        'comprometido_unidades': stock_erp.comprometido_unidades + quantity,
                    })

        if transfer_lines and not skip_wms_recalc:
            existing_transfer_lines = transfer_lines.exists()
            if existing_transfer_lines:
                existing_transfer_lines.update_qty_pending_done_invoiced_batch()
                existing_transfer_lines.update_availability_sql()

        #Al borrar la línea, lo que tenía enviado a Digip vuelve a estar disponible.
        self.env['stock.erp'].recompute_enviado_digip_by_products(released_products)
        #Y si la tarea se quedó sin líneas en ese movimiento, se desvincula.
        surviving_moves = affected_moves.exists()
        if surviving_moves:
            surviving_moves.recompute_task_ids()
        return res
    
    def _create_product_moves(self, stock_erp):
        task_id = self.task_id
        origin = self.transfer_line_id.transfer_id.origin if self.transfer_line_id else ''
        self.env['product.moves'].create({
            'origin': origin,
            'partner_id': self.task_id.partner_id.id if self.task_id.partner_id else False,
            'sale_id': self.transfer_line_id.transfer_id.sale_id.id if self.transfer_line_id.transfer_id.sale_id else False,
            'stock_erp_id': stock_erp.id,
            'task_id': task_id.id,
            'product_id': self.product_id.id,
            'quantity': self.quantity_picked,
            'date': fields.Datetime.now(),
            'type': 'income',
            'reason': 'disassembly',
        })

    def unlink_task_line(self):
        for line in self:
            line.unlink()
        return True

    @api.onchange('transfer_line_id', 'quantity')
    def onchange_quantity(self):
        for record in self:
            if not record.transfer_line_id:
                continue

            if record.quantity < 0:
                raise ValidationError(_("La demanda no puede ser negativa."))
            elif record.quantity == 0:
                raise ValidationError(_("La demanda no puede ser cero. Si desea eliminar la línea, por favor use el botón de eliminar."))
                
            old_quantity = 0
            if record._origin and record._origin.id:
                old_quantity = record._origin.quantity or 0

            available_qty = record.transfer_line_id.qty_pending + old_quantity
            if record.quantity > available_qty:
                raise ValidationError(_(
                    "No puede asignar %(quantity)s unidades.\n\n"
                    "Pendiente actual en transferencia: %(pending)s\n"
                    "Cantidad actual de esta línea: %(old_quantity)s\n"
                    "Disponible real para esta línea: %(available)s"
                ) % {
                    'quantity': record.quantity,
                    'pending': record.transfer_line_id.qty_pending,
                    'old_quantity': old_quantity,
                    'available': available_qty,
                })
    
    def _get_stock_move_erp(self):
        """Movimiento de stock ERP que corresponde a esta línea de tarea."""
        self.ensure_one()
        if not self.product_id:
            return self.env['stock.moves.erp']

        domain = [('product_id', '=', self.product_id.id)]
        if self.sale_line_id:
            domain += [('sale_line_id', '=', self.sale_line_id.id)]
        elif self.preselection_line_id:
            domain += [('preselection_line_id', '=', self.preselection_line_id.id)]
        else:
            #Sin venta ni preselección no hay movimiento al que engancharse.
            return self.env['stock.moves.erp']

        return self.env['stock.moves.erp'].search(domain, limit=1)

    def _link_tasks_to_stock_moves(self):
        """
        Engancha la tarea al movimiento apenas nace la línea, no recién al
        enviar a Digip, para que task_ids tenga todas las tareas vivas.
        Las canceladas y deshechas no se vinculan.
        """
        for line in self:
            task = line.task_id
            if not task or task.state_preparation in ('cancel', 'undone'):
                continue

            move = line._get_stock_move_erp()
            if move and task.id not in move.task_ids.ids:
                move.write({'task_ids': [(4, task.id)]})

    @api.model
    def create(self, vals):
        res = super().create(vals)
        res._link_tasks_to_stock_moves()
        for line in res:
            if not line.task_id:
                continue

            if not line.task_id.is_invoice_advanced:
                continue

            if line.task_id.is_invoice_advanced:
                account_moves_line = self.env['account.move.line'].search([('sale_line_ids', 'in', [line.sale_line_id.id]), ('move_id.move_type', '=', 'out_invoice')])
                if not account_moves_line:
                    continue

                moves = account_moves_line.mapped('move_id')
                for move in moves:
                    if line.task_id not in move.task_ids: #ejemplo: si la tarea no está en move.task_ids, entonces la agregamos
                        move.write({'task_ids': [(4, line.task_id.id)]})
                        line.task_id.write({'invoice_state': 'invoiced'})
        return res