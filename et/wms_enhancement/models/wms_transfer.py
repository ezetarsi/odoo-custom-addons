from odoo import models, fields, api, _
from odoo.exceptions import UserError, ValidationError
from odoo.tools.float_utils import float_compare
from odoo.osv import expression
from psycopg2 import sql
import math
import logging
_logger = logging.getLogger(__name__)


class WMSTransfer(models.Model):
    _name = 'wms.transfer'
    _inherit=['mail.thread', 'mail.activity.mixin']

    name = fields.Char()
    partner_id = fields.Many2one(string="Cliente", comodel_name="res.partner", tracking=True)
    partner_address_id = fields.Many2one(string="Dirección de Entrega", comodel_name="res.partner", tracking=True)
    province_partner_address_id = fields.Many2one(string="Provincia", comodel_name="res.country.state", related="partner_address_id.state_id", store=True)
    operation_type = fields.Selection(string="Tipo de Operación", selection=[
        ('incoming', 'Ingreso'),
        ('return', 'Devolución'),
        ('internal', 'Interno'),
        ('outgoing', 'Entrega'),
    ], tracking=True)
    state = fields.Selection(string="Estado", selection=[
        ('cancel', 'Cancelado'),
        ('no', 'No aplica'),
        ('pending', 'Pendiente'),
        ('process', 'En Proceso'),
        ('finished', 'Finalizada')
    ], default='no', compute="_compute_state", tracking=True, store=True)
    sale_type = fields.Char(string="TIPO", tracking=True)
    preselection_id = fields.Many2one(string="Preselección", comodel_name="wms.preselection", tracking=True)
    sale_id = fields.Many2one(string="Pedido de Venta", comodel_name="sale.order", tracking=True)
    purchase_id = fields.Many2one(string="Pedido de Compra", comodel_name="purchase.order", tracking=True)
    invoice_ids = fields.One2many(string="Facturas", comodel_name="account.move", inverse_name="transfer_id")
    line_ids = fields.One2many(string="Líneas de  Transferencia", comodel_name="wms.transfer.line", inverse_name="transfer_id")
    available_line_ids = fields.One2many(
        comodel_name='wms.transfer.line',
        inverse_name='transfer_id',
        string='Líneas de Transferencia Disponibles',
        domain=[('is_available', '=', True)],
    )
    task_ids = fields.One2many(string="Tareas", comodel_name="wms.task", inverse_name="transfer_id")
    all_task_ids = fields.Many2many(
        comodel_name='wms.task',
        string='Todas las Tareas',
        compute='_compute_all_task_ids',
    )
    task_count = fields.Integer(
        string="Tareas",
        compute="_compute_all_task_ids",
    )
    lines_count = fields.Integer(string="Cantidad de Líneas", compute="_compute_lines_count")
    origin = fields.Char(string="Documento", tracking=True)
    company_id = fields.Many2one(string="Compañía", comodel_name="res.company", tracking=True)
    total_bultos = fields.Float(string="Bultos", compute="_compute_total_bultos", store=True)
    total_bultos_entrega_inmediata = fields.Float(string="Bultos Entrega Inmediata", compute="_compute_total_bultos")
    total_bultos_prepared = fields.Float(string="Bultos Preparados", compute="_compute_total_bultos_prepared", store=True)
    total_bultos_invoiced = fields.Float(string="Bultos Facturados", compute="_compute_total_bultos_invoiced", store=True)
    total_available_percentage = fields.Float(string="Porcentaje Disponible", compute="_compute_total_available_percentage", store=True)
    is_merge = fields.Boolean(string="¿Es Transferencia Merge?", default=False, store=True)
    
    # ETIQUETA
    partner_tag_ids = fields.Many2many(
        comodel_name="res.partner.category",
        string="Etiquetas",
        related="partner_id.category_id",
        relation="wms_transfer_partner_category_rel",
        column1="transfer_id",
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


    product_ids = fields.Many2many(
        comodel_name='product.product',
        string='Productos',
        compute='_compute_product_ids',
        store=True
    )
    
    available_pending_line_ids = fields.Many2many(
        'wms.transfer.line',
        string='Líneas de Transferencia Pendientes',
        compute='_compute_available_pending_line_ids',
    )
    
    #CLIENTE BLOQUEADO
    is_debtor = fields.Boolean(string="Deudor", store=True)
    is_not_receive = fields.Boolean(string="No Recibe", store=True)
    is_priority = fields.Boolean(string="Prioritario", store=True)


    # --------------------------------------
    # -------------- COMPUTES --------------
    # --------------------------------------

    @api.depends('available_line_ids', 'available_line_ids.qty_pending')
    def _compute_available_pending_line_ids(self):
        for record in self:
            record.available_pending_line_ids = record.available_line_ids.filtered(
                lambda line: line.qty_pending > 0
            )
            
    @api.depends(
        'line_ids.is_available',
        'line_ids.qty_demand',
        'line_ids.qty_pending',
        'line_ids.qty_preparation',
        'line_ids.qty_done',
        'line_ids.qty_invoiced',
    )
    def _compute_state(self):
        for record in self:
            # Si fue cancelada manualmente, no la recalculamos
            if record.state == 'cancel':
                record.state = 'cancel'
                continue

            lines = record.line_ids.filtered(lambda l: l.is_available)
            if not lines:
                record.state = 'no'
                continue

            total_demand = sum(lines.mapped('qty_demand'))
            total_pending = sum(lines.mapped('qty_pending'))
            total_preparation = sum(lines.mapped('qty_preparation'))
            total_done = sum(lines.mapped('qty_done'))

            if total_demand <= 0:
                record.state = 'no'

            elif total_done >= total_demand:
                record.state = 'finished'

            elif total_preparation > 0 or total_done > 0:
                record.state = 'process'

            elif total_pending > 0:
                record.state = 'pending'

            else:
                record.state = 'pending'
                

    @api.depends('available_line_ids.product_id')
    def _compute_product_ids(self):
        for record in self:
            record.product_ids = record.available_line_ids.mapped('product_id')


    @api.depends('available_line_ids.category_producto_id')
    def _compute_category_producto_ids(self):
        for record in self:
            record.category_producto_ids = record.available_line_ids.mapped('category_producto_id')

    @api.onchange('task_count')
    def _onchange_state(self):
        for record in self:
            if record.task_count > 0 and record.state == 'pending':
                record.state = 'process'                

    def _compute_all_task_ids(self):
        Task = self.env['wms.task']

        for transfer in self:
            tasks = Task.search([
                '|',
                ('transfer_id', '=', transfer.id),
                ('transfer_ids', 'in', transfer.id),
            ])
            transfer.all_task_ids = tasks
            transfer.task_count = len(tasks)

    @api.depends('available_line_ids')
    def _compute_lines_count(self):
        for rec in self:
            rec.lines_count = len(rec.available_line_ids)

    @api.depends('line_ids.is_available', 'line_ids.bultos', 'line_ids.available_percent')
    def _compute_total_bultos(self):
        for record in self:
            lines = record.line_ids.filtered(lambda l: l.is_available)
            record.total_bultos = sum(lines.mapped('bultos'))
            limit_available_min = self.env['ir.config_parameter'].sudo().get_param('wms_enhancement.wms_transfer_available_limit')
            #ENTREGAS INMEDIATAS
            entrega_inmediata_lines = lines.filtered(lambda l: l.available_percent >= float(limit_available_min) and l.qty_pending > 0)
            record.total_bultos_entrega_inmediata = sum((line.qty_pending or 0) / (line.uxb or 1) for line in entrega_inmediata_lines)

    @api.depends('line_ids.is_available', 'line_ids.qty_done', 'line_ids.uxb')
    def _compute_total_bultos_prepared(self):
        for record in self:
            total = 0
            for line in record.line_ids.filtered(lambda l: l.is_available):
                if line.uxb:
                    total += line.qty_done / line.uxb
            record.total_bultos_prepared = total

    @api.depends('line_ids.is_available', 'line_ids.qty_invoiced', 'line_ids.uxb')
    def _compute_total_bultos_invoiced(self):
        for record in self:
            total = 0
            for line in record.line_ids.filtered(lambda l: l.is_available):
                if line.uxb:
                    total += line.qty_invoiced / line.uxb
            record.total_bultos_invoiced = total

    @api.depends('line_ids.is_available', 'line_ids.available_percent')
    def _compute_total_available_percentage(self):
        for record in self:
            lines = record.line_ids.filtered(lambda l: l.is_available)
            if lines:
                record.total_available_percentage = sum(lines.mapped('available_percent')) / len(lines)
            else:
                record.total_available_percentage = 0

    #--------------------------------------------
    # --------------- ACTIONS -------------------
    #--------------------------------------------
    @api.model
    def create(self, vals):
        if vals.get('name', 'New') in (False, 'New', '/'):
            vals['name'] = self.env['ir.sequence'].next_by_code('wms.transfer') or 'New'

        sale_id = vals.get('sale_id')
        if sale_id and 'origin' in self._fields and not vals.get('origin'):
            sale = self.env['sale.order'].browse(sale_id)
            if sale.exists():
                vals['origin'] = sale.name

        purchase_id = vals.get('purchase_id')
        if purchase_id and 'origin' in self._fields and not vals.get('origin'):
            purchase = self.env['purchase.order'].browse(purchase_id)
            if purchase.exists():
                vals['origin'] = purchase.name


        preselection_id = vals.get('preselection_id')
        if preselection_id and 'origin' in self._fields and not vals.get('origin'):
            preselection = self.env['wms.preselection'].browse(preselection_id)
            if preselection.exists():
                vals['origin'] = preselection.name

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
        return super().create(vals)  
    
    def write(self, vals):
        if 'partner_id' in vals or 'partner_address_id' in vals:
            partner_id = vals.get('partner_id', self.partner_id.id)
            partner_address_id = vals.get('partner_address_id', self.partner_address_id.id)
            wms_partner_blocked = self.env['wms.partner.blocked'].search(['|', ('partner_id', '=', partner_id), 
                                                                        ('partner_id', '=', partner_address_id)], limit=1)
            if wms_partner_blocked:
                vals['is_debtor'] = wms_partner_blocked.is_debtor
                vals['is_not_receive'] = wms_partner_blocked.is_not_receive
                vals['is_priority'] = wms_partner_blocked.is_priority
            else:
                vals['is_debtor'] = False
                vals['is_not_receive'] = False
                vals['is_priority'] = False
        return super().write(vals)    
    
    def action_open_wms_tasks(self):
        self.ensure_one()

        tasks = self.env['wms.task'].search([
            '|',
            ('transfer_id', '=', self.id),
            ('transfer_ids', 'in', self.id),
        ])

        if not tasks:
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': _('Tareas'),
                    'message': _('Esta transferencia no tiene tareas asociadas.'),
                    'type': 'warning',
                    'sticky': False,
                }
            }

        if len(tasks) == 1:
            return {
                'type': 'ir.actions.act_window',
                'name': _('Tarea WMS'),
                'res_model': 'wms.task',
                'view_mode': 'form',
                'res_id': tasks.id,
                'target': 'current',
            }

        return {
            'type': 'ir.actions.act_window',
            'name': _('Tareas WMS'),
            'res_model': 'wms.task',
            'view_mode': 'tree,form',
            'domain': [('id', 'in', tasks.ids)],
            'target': 'current',
        }
    
    def update_availability(self):
        lines = self.mapped('available_line_ids')
        if lines:
            lines.update_availability_sql()

    def action_split_into_tasks(self, max_lines=30, max_bultos=30):
        """
        Crea tareas consumiendo qty_pending de las líneas disponibles.
        Soporta partir una misma wms.transfer.line entre múltiples tareas.

        Optimizado:
        - No escribe qty_pending / qty_preparation dentro del while.
        - Usa pending_by_line en memoria.
        - Al final recalcula cantidades desde wms.task.line con batch.
        """
        # VALIDAR CLIENTE BLOQUEADO
        self.action_validate_partner()
        limit_available_min = self.env['ir.config_parameter'].sudo().get_param('wms_enhancement.wms_transfer_available_limit')
        total_created_tasks = self.env['wms.task']
        for record in self:
            if record.state in ['finished', 'cancel']:
                raise UserError(_('No se pueden crear tareas para una transferencia finalizada o cancelada.'))

            lines = record.line_ids.filtered(lambda l:
                float_compare(l.available_percent or 0.0, 100.0, precision_digits=6) == 0
                and (l.qty_pending or 0) > 0
            )

            if not lines:
                raise UserError(_("No hay disponibilidad de stock físico para generar tareas o las mismas ya fueron creadas."))

            # Pendientes en memoria. Esto evita hacer write por cada corte.
            pending_by_line = {
                line.id: int(line.qty_pending or 0)
                for line in lines
            }

            bucket = []
            bucket_bultos = 0.0
            bucket_distinct_lines = set()

            def close_bucket():
                nonlocal bucket, bucket_bultos, bucket_distinct_lines, total_created_tasks

                if not bucket:
                    return

                task = record._wms_create_task_from_bucket(bucket)
                total_created_tasks |= task

                bucket = []
                bucket_bultos = 0.0
                bucket_distinct_lines = set()

            for wtl in lines:
                if not wtl.uxb or wtl.uxb <= 0:
                    raise UserError(_(
                        "La línea %s (%s) no tiene UxB válido (uxb=%s)."
                    ) % (wtl.id, wtl.product_id.display_name, wtl.uxb))

                while pending_by_line.get(wtl.id, 0) > 0:

                    # Si ya llegué al máximo de líneas distintas y esta línea todavía no está en el bucket,
                    # cierro la tarea actual.
                    if len(bucket_distinct_lines) >= max_lines and wtl.id not in bucket_distinct_lines:
                        close_bucket()

                    remaining_bucket_bultos = max_bultos - bucket_bultos
                    if float_compare(remaining_bucket_bultos, 0.0, precision_digits=6) <= 0:
                        close_bucket()
                        remaining_bucket_bultos = max_bultos

                    pending_units = pending_by_line[wtl.id]
                    pending_bultos = pending_units / float(wtl.uxb)
                    take_bultos = min(pending_bultos, remaining_bucket_bultos)
                    take_units = int(take_bultos * wtl.uxb)

                    # Seguridad por si hay decimales raros o queda menos cantidad pendiente.
                    take_units = min(take_units, pending_units)
                    if take_units <= 0:
                        close_bucket()
                        continue

                    # Recalculo bultos reales según unidades tomadas.
                    real_take_bultos = take_units / float(wtl.uxb)
                    bucket.append({
                        'line': wtl,
                        'qty': take_units,
                        'bultos': real_take_bultos,
                    })
                    
                    bucket_bultos += real_take_bultos
                    bucket_distinct_lines.add(wtl.id)
                    pending_by_line[wtl.id] -= take_units
                    reached_bultos = float_compare(bucket_bultos, max_bultos, precision_digits=6) >= 0
                    reached_lines = len(bucket_distinct_lines) >= max_lines
                    if reached_bultos or reached_lines:
                        close_bucket()
            close_bucket()
            # Ahora sí recalcula todo desde las wms.task.line creadas.
            lines.update_qty_pending_done_invoiced_batch()
            # Después de actualizar qty_pending, recalcula disponibilidad.
            record.update_availability()
            record._compute_total_available_percentage()
            record._compute_state()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Tareas WMS'),
            'res_model': 'wms.task',
            'view_mode': 'tree,form',
            'domain': [('id', 'in', total_created_tasks.ids)],
            'target': 'current',
        }

    def _wms_create_task_from_bucket(self, bucket):
        """
        bucket: lista de dicts {'line': wtl, 'qty': unidades, 'bultos': bultos}
        Crea wms.task + wms.task.line.
        Ajustá los campos a tu modelo real.
        """
        self.ensure_one()

        task = self.env['wms.task'].create({
            'transfer_id': self.id,
            'type': 'preparation',
            'invoicing_type': self.sale_type,
            'state_preparation': 'pending',
            'digip_state': 'no',
            'partner_id': self.partner_id.id,
            'partner_address_id': self.partner_address_id.id,
            'company_id': self.company_id.id,
        })

        grouped = {}
        for chunk in bucket:
            wtl = chunk['line']
            grouped.setdefault(wtl.id, {'line': wtl, 'qty': 0})
            grouped[wtl.id]['qty'] += int(chunk['qty'])

        vals_list = []
        for data in grouped.values():
            wtl = data['line']
            qty = data['qty']
            vals_list.append({
                'task_id': task.id,
                'transfer_line_id': wtl.id,
                'sale_line_id': wtl.sale_line_id.id,
                'product_id': wtl.product_id.id,
                'quantity': qty,
                'lot': wtl.lot_name,
            })

        self.env['wms.task.line'].create(vals_list)
        task.calculate_bultos_demand()
        return task
    
    # def action_create_task(self):
    #     for record in self:
    #         if record.available_line_ids:
    #             task = self.env['wms.task'].create({
    #                     'transfer_id': self.id,
    #                     'type': 'preparation',
    #                     'invoicing_type': self.sale_type,
    #                     'state_preparation': 'pending',
    #                     'digip_state': 'no',
    #                     'partner_id': self.partner_id.id,
    #                     'partner_address_id': self.partner_address_id.id,
    #                     'company_id': self.company_id.id,
    #                 })
    #             product_list = []
    #             for line in record.available_line_ids:
    #                 product_info = {                        
    #                     'task_id': task.id,
    #                     'transfer_line_id': line.id,
    #                     'sale_line_id': line.sale_line_id.id,
    #                     'preselection_line_id': line.preselection_line_id.id,
    #                     'product_id': line.product_id.id,
    #                     'quantity': line.qty_demand,
    #                     'lot': line.lot_name,
    #                 }
    #                 product_list.append(product_info)
    #                 line.qty_pending = 0
    #                 line.qty_preparation = line.qty_demand

    #             task_lines = self.env['wms.task.line'].create(product_list)
    #             record.update_availability()
    #         else:
    #             raise UserError('No hay líneas disponibles para crear una tarea')
    #     return {
    #         'type': 'ir.actions.act_window',
    #         'name': _('Tarea WMS'),
    #         'res_model': 'wms.task',
    #         'view_mode': 'form',
    #         'res_id': task.id,
    #         'target': 'current',
    #     }
        
    def action_create_task(self):
        task = False
        self.action_validate_partner()
        for record in self:
            lines = record.available_line_ids.filtered(lambda l: l.qty_pending > 0)
            if not lines:
                raise UserError('No hay líneas disponibles para crear una tarea')

            task = self.env['wms.task'].create({
                'transfer_id': record.id,
                'type': 'preparation',
                'invoicing_type': record.sale_type,
                'state_preparation': 'pending',
                'digip_state': 'no',
                'partner_id': record.partner_id.id,
                'partner_address_id': record.partner_address_id.id,
                'company_id': record.company_id.id,
            })

            product_list = []
            for line in lines:
                product_list.append({
                    'task_id': task.id,
                    'transfer_line_id': line.id,
                    'sale_line_id': line.sale_line_id.id,
                    'preselection_line_id': line.preselection_line_id.id,
                    'product_id': line.product_id.id,
                    'quantity': line.qty_pending,
                    'lot': line.lot_name,
                })

            self.env['wms.task.line'].create(product_list)
            lines.update_qty_pending_done_invoiced_batch()
            record.update_availability()
            record._compute_total_available_percentage()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Tarea WMS'),
            'res_model': 'wms.task',
            'view_mode': 'form',
            'res_id': task.id,
            'target': 'current',
        }        
        
    #ACTION PARA DIVIDIR LAS LINEAS DE TAREGAS QUE QUIERO GENERAR EN BASE A LA CANTIDAD DE BULTOS O LA CANTIDAD DE LÍNEAS DISTINTAS
    def action_wizard_split_tasks(self):
        self.action_validate_partner()
        for record in self:
            if record.state in ['finished', 'cancel']:
                raise UserError('No se pueden crear tareas para una transferencia finalizada o cancelada.')
            limit_available_min = self.env['ir.config_parameter'].sudo().get_param('wms_enhancement.wms_transfer_available_limit')
            lines = record.available_line_ids.filtered(lambda l:
                float_compare(l.available_percent, float(limit_available_min), precision_digits=6) >= 0
                and (l.qty_pending or 0) > 0
            )

            if not lines:
                raise UserError(_("No hay disponibilidad de stock físico para generar tareas o las mismas ya fueron creadas."))

        return {
            'type': 'ir.actions.act_window',
            'name': _('Configurar División de Tareas'),
            'res_model': 'split.tasks.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_transfer_id': self.id,
            }
        }

    def action_update_wms_transfer_lines(self):
        for record in self:
            transfer_lines = record.mapped('available_line_ids')
            if transfer_lines:
                transfer_lines.update_qty_pending_done_invoiced_batch()
                
    def update_demand_from_sale(self):
        for record in self:
            for line in record.available_line_ids:
                corresponding_sale_line = record.sale_id.order_line.filtered(lambda l: l.id == line.sale_line_id.id)
                if corresponding_sale_line:
                    line.write({
                        'bultos': corresponding_sale_line.product_packaging_qty,
                        'uxb': corresponding_sale_line.product_packaging_id.qty or False,
                        'qty_demand': corresponding_sale_line.product_uom_qty,
                    })

    def action_close_transfer(self):
        return
    
    def action_open_purchase(self):
        self.ensure_one()
        if not self.purchase_id:
            return False

        return {
            'type': 'ir.actions.act_window',
            'name': _('Pedido de Compra'),
            'res_model': 'purchase.order',
            'view_mode': 'form',
            'res_id': self.purchase_id.id,
            'target': 'current',
        }

    def action_open_preselection(self):
        self.ensure_one()
        if not self.preselection_id:
            return False

        return {
            'type': 'ir.actions.act_window',
            'name': _('Pedido de Preselección'),
            'res_model': 'wms.preselection',
            'view_mode': 'form',
            'res_id': self.preselection_id.id,
            'target': 'current',
        }
    
    def action_open_sale(self):
        self.ensure_one()
        if not self.sale_id:
            return False

        return {
            'type': 'ir.actions.act_window',
            'name': _('Pedido de Venta'),
            'res_model': 'sale.order',
            'view_mode': 'form',
            'res_id': self.sale_id.id,
            'target': 'current',
        }

    def action_open_import_container_excel_task_wizard(self):
        self.ensure_one()
        if not self.id:
            raise UserError(_("La transferencia debe estar guardada para importar contenedores desde Excel."))

        return {
            'type': 'ir.actions.act_window',
            'name': _('Importar Contenedores desde Excel'),
            'res_model': 'import.container.excel.task.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_wms_transfer_id': self.id,
            }
        }
        
    def action_cancel(self):
        for record in self:
            if record.state == 'finished':
                raise UserError('No se puede cancelar una transferencia finalizada.')
            if record.task_ids and record.task_ids.filtered(lambda t: t.digip_state != 'no'):
                raise UserError('No se puede cancelar la transferencia, tiene tareas asociadas que fueron enviadas a DIGIP.')
            #cancelamos las tareas asociadas que no fueron enviadas a DIGIP
            record.task_ids.filtered(lambda t: t.digip_state == 'no').write({'state_preparation': 'cancel'})
            record.state = 'cancel'
            
    def action_open_split_transfer_task_wizard(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Dividir Tarea de Transferencia'),
            'res_model': 'wms.split.transfer.task.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_wms_transfer_id': self.id,
            }
        }

    def action_open_merge_transfers_task_wizard(self):
        if not self:
            raise UserError(_("Debe seleccionar al menos una transferencia."))

        return {
            'type': 'ir.actions.act_window',
            'name': _('Merge Transferencias en Tarea'),
            'res_model': 'wms.merge.transfers.task.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_wms_transfer_ids': [(6, 0, self.ids)],
                'active_ids': self.ids,
                'active_model': 'wms.transfer',
            }   
        }

    def action_update_availability(self):
        for record in self:
            lines = record.mapped('available_line_ids')
            if lines:
                lines.update_availability_sql()
            record._compute_total_available_percentage()
        
    def action_validate_partner(self):
        for record in self:
            if record.partner_id:
                wms_partner_blocked = self.env['wms.partner.blocked'].search([('partner_id', '=', record.partner_id.id)], limit=1)
                if wms_partner_blocked:
                    if wms_partner_blocked.is_debtor:
                        raise ValidationError(_("El cliente: %s, de esta Transferencia tiene deudas pendientes, no se puede enviar.") % record.partner_id.name)
                    elif wms_partner_blocked.is_not_receive:
                        raise ValidationError(_("El cliente: %s, de esta Transferencia no recibe, no se puede enviar.") % record.partner_id.name)
    
    
    # --------------------------------------
    #
    #   FUNCIONALIDAD INTELIGENTE MERGE
    #
    # --------------------------------------
    def action_smart_create_tasks(self, max_bultos=30, max_lines=30):
        """
        Acción inteligente:
        - Agrupa transferencias compatibles.
        - Si una transferencia no puede agruparse, crea tarea normal.
        - Si varias son compatibles, crea tarea mergeada.
        - Todas las tareas respetan máximo 30 bultos.
        """
        if not self:
            raise UserError(_("Debe seleccionar al menos una transferencia."))

        created_tasks = self.env['wms.task']
        skipped = []

        valid_transfers = self.env['wms.transfer']

        for transfer in self:
            reason = transfer._smart_skip_reason()
            if reason:
                skipped.append("%s: %s" % (transfer.name, reason))
                continue
            valid_transfers |= transfer

        if not valid_transfers:
            raise UserError(_("No hay transferencias válidas para crear tareas.\n\n%s") % "\n".join(skipped))

        grouped = {}
        normal_transfers = self.env['wms.transfer']
        lines_by_transfer = {}

        for transfer in valid_transfers:
            lines = transfer._smart_get_taskable_lines()
            if not lines:
                skipped.append("%s: no tiene líneas pendientes con disponibilidad completa." % transfer.name)
                continue

            lines_by_transfer[transfer.id] = lines
            key = transfer._smart_merge_key()
            if not key:
                normal_transfers |= transfer
                continue

            grouped.setdefault(key, self.env['wms.transfer'])
            grouped[key] |= transfer
        # Transferencias que no tienen criterios completos para merge:
        # igual crean tarea normal.
        for transfer in normal_transfers:
            lines = lines_by_transfer.get(transfer.id)
            if lines:
                created_tasks |= transfer._smart_create_tasks_from_lines(
                    lines=lines,
                    max_bultos=max_bultos,
                    max_lines=max_lines,
                )

        # Grupos compatibles.
        for key, transfers in grouped.items():
            group_lines = self.env['wms.transfer.line']

            for transfer in transfers:
                group_lines |= lines_by_transfer.get(transfer.id, self.env['wms.transfer.line'])

            if not group_lines:
                continue

            created_tasks |= transfers._smart_create_tasks_from_lines(
                lines=group_lines,
                max_bultos=max_bultos,
                max_lines=max_lines,
            )

        if not created_tasks:
            raise UserError(_("No se creó ninguna tarea.\n\n%s") % "\n".join(skipped))

        return {
            'type': 'ir.actions.act_window',
            'name': _('Tareas WMS creadas'),
            'res_model': 'wms.task',
            'view_mode': 'tree,form',
            'domain': [('id', 'in', created_tasks.ids)],
            'target': 'current',
        }


    def action_merge(self):
        """
        Mantengo este nombre por compatibilidad, pero ahora llama a la acción inteligente.
        """
        return self.action_smart_create_tasks(max_bultos=30, max_lines=30)
    
    
    #---------------------------------------
    #
    #       HELPERS PARA MERGE INTELIGENTE
    #
    #---------------------------------------

    def _smart_qty_to_prepare(self, line):
        """
        Calcula cuánto mandar a tarea según el porcentaje disponible.
        Ejemplo:
        qty_pending = 100
        available_percent = 25
        resultado = 25
        """
        self.ensure_one()
        qty_pending = int(line.qty_pending or 0)
        available_percent = line.available_percent or 0.0

        if qty_pending <= 0:
            return 0

        if available_percent >= 100:
            return qty_pending

        qty = int(math.floor(qty_pending * available_percent / 100.0))
        if qty <= 0:
            return 0
        return min(int(qty), qty_pending)

    def _smart_skip_reason(self):
        self.ensure_one()

        if self.state in ('cancel', 'finished', 'no'):
            return _("estado no válido: %s") % self.state

        if self.partner_id:
            wms_partner_blocked = self.env['wms.partner.blocked'].search([
                ('partner_id', '=', self.partner_id.id)
            ], limit=1)

            if wms_partner_blocked:
                if wms_partner_blocked.is_debtor:
                    return _("cliente con deudas pendientes")
                if wms_partner_blocked.is_not_receive:
                    return _("cliente marcado como no recibe")

        return False


    def _smart_merge_key(self):
        """
        Criterio para agrupar transferencias.
        Si falta un dato, devuelve False y la transferencia va como tarea normal.
        """
        self.ensure_one()

        sale = self.sale_id

        if not sale:
            return False

        values = [
            self.partner_id.id,
            self.partner_address_id.id,
            self.company_id.id,
            self.sale_type,
            sale.payment_term_id.id,
            sale.pricelist_id.id,
            sale.partner_invoice_id.id,
            sale.currency_id.id,
        ]

        if any(not value for value in values):
            return False

        return (
            self.partner_id.id,
            self.partner_address_id.id,
            self.company_id.id,
            self.sale_type,
            sale.payment_term_id.id,
            sale.pricelist_id.id,
            sale.partner_invoice_id.id,
            sale.currency_id.id,
        )


    def _smart_get_taskable_lines(self):
        self.ensure_one()
        limit_available_min = self.env['ir.config_parameter'].sudo().get_param('wms_enhancement.wms_transfer_available_limit')
        return self.available_line_ids.filtered(lambda line:
            line.product_id
            and line.product_id.default_code
            and line.is_available
            and line.qty_pending > 0
            and line.uxb
            and line.uxb > 0
            and float_compare(line.available_percent, float(limit_available_min), precision_digits=6) >= 0
        )
        
    def _smart_create_tasks_from_lines(self, lines, max_bultos=30, max_lines=30):
        created_tasks = self.env['wms.task']

        if not lines:
            return created_tasks

        pending_by_line = {
            line.id: self._smart_qty_to_prepare(line)
            for line in lines
        }

        pending_by_line = {
            line_id: qty
            for line_id, qty in pending_by_line.items()
            if qty > 0
        }
        
        bucket = []
        bucket_bultos = 0.0
        bucket_distinct_lines = set()

        def close_bucket():
            nonlocal bucket, bucket_bultos, bucket_distinct_lines, created_tasks

            if not bucket:
                return

            task = self._smart_create_task_from_bucket(bucket)
            created_tasks |= task

            bucket = []
            bucket_bultos = 0.0
            bucket_distinct_lines = set()

        for line in lines.sorted(lambda l: (l.transfer_id.id, l.id)):
            if not line.uxb or line.uxb <= 0:
                raise UserError(_(
                    "La línea %s (%s) no tiene UxB válido."
                ) % (line.id, line.product_id.display_name))

            while pending_by_line.get(line.id, 0) > 0:
                if len(bucket_distinct_lines) >= max_lines and line.id not in bucket_distinct_lines:
                    close_bucket()

                remaining_bucket_bultos = max_bultos - bucket_bultos

                if float_compare(remaining_bucket_bultos, 0.0, precision_digits=6) <= 0:
                    close_bucket()
                    remaining_bucket_bultos = max_bultos

                pending_units = pending_by_line[line.id]
                pending_bultos = pending_units / float(line.uxb)

                take_bultos = min(pending_bultos, remaining_bucket_bultos)
                take_units = int(take_bultos * line.uxb)
                take_units = min(take_units, pending_units)

                if take_units <= 0:
                    close_bucket()
                    continue

                real_take_bultos = take_units / float(line.uxb)

                bucket.append({
                    'line': line,
                    'qty': take_units,
                    'bultos': real_take_bultos,
                })

                bucket_bultos += real_take_bultos
                bucket_distinct_lines.add(line.id)
                pending_by_line[line.id] -= take_units

                reached_bultos = float_compare(bucket_bultos, max_bultos, precision_digits=6) >= 0
                reached_lines = len(bucket_distinct_lines) >= max_lines

                if reached_bultos or reached_lines:
                    close_bucket()

        close_bucket()

        affected_lines = lines
        affected_transfers = affected_lines.mapped('transfer_id')

        affected_lines.update_qty_pending_done_invoiced_batch()

        for transfer in affected_transfers:
            transfer.update_availability()
            transfer._compute_total_available_percentage()
            transfer._compute_state()

        return created_tasks


    def _smart_create_task_from_bucket(self, bucket):
        TransferLine = self.env['wms.transfer.line']
        bucket_lines = TransferLine

        for item in bucket:
            bucket_lines |= item['line']

        bucket_transfers = bucket_lines.mapped('transfer_id')
        base_transfer = bucket_transfers[0]

        is_merge_task = len(bucket_transfers) > 1

        vals = {
            'type': 'preparation',
            'invoicing_type': base_transfer.sale_type,
            'state_preparation': 'pending',
            'digip_state': 'no',
            'partner_id': base_transfer.partner_id.id,
            'partner_address_id': base_transfer.partner_address_id.id,
            'company_id': base_transfer.company_id.id,
            'origin': bucket_transfers._smart_origin(),
            'is_merge': is_merge_task,
        }

        if is_merge_task:
            vals.update({
                'transfer_id': False,
                'transfer_ids': [(6, 0, bucket_transfers.ids)],
            })
        else:
            vals.update({
                'transfer_id': base_transfer.id,
                'transfer_ids': [(6, 0, [])],
            })

        task = self.env['wms.task'].create(vals)

        grouped = {}

        for item in bucket:
            line = item['line']
            grouped.setdefault(line.id, {
                'line': line,
                'qty': 0,
            })
            grouped[line.id]['qty'] += int(item['qty'])

        vals_list = []

        for data in grouped.values():
            line = data['line']
            qty = data['qty']

            vals_list.append({
                'task_id': task.id,
                'transfer_line_id': line.id,
                'sale_line_id': line.sale_line_id.id or False,
                'preselection_line_id': line.preselection_line_id.id or False,
                'product_id': line.product_id.id,
                'quantity': qty,
                'lot': line.lot_name,
            })

        self.env['wms.task.line'].create(vals_list)

        task.calculate_bultos_demand()

        if is_merge_task:
            bucket_transfers.write({'is_merge': True})

        return task


    def _smart_origin(self):
        origins = [origin for origin in self.mapped('origin') if origin]
        if origins:
            return ', '.join(origins)
        return ', '.join(self.mapped('name'))


class WMSTransferLine(models.Model):
    _name = 'wms.transfer.line'
    
    
    name = fields.Char()
    transfer_id = fields.Many2one(string="Transferencia", comodel_name="wms.transfer")
    state = fields.Selection(string="Estado", selection=[
        ('pending', 'Pendiente'),
        ('preparation', 'En Preparación'),
        ('done', 'Hecho'),
    ], store=True)
    invoice_state = fields.Selection(string="Estado de Facturación", selection=[
        ('no', 'No Facturado'),
        ('partial', 'Parcial'),
        ('total', 'Facturado'),
    ], store=True)
    state_transfer = fields.Selection(string="Estado Transferencia", related="transfer_id.state", store=True)
    product_id = fields.Many2one(string="Producto", comodel_name="product.product")
    sale_line_id = fields.Many2one(string="Línea del Pedido de Venta", comodel_name="sale.order.line")
    preselection_line_id = fields.Many2one(string="Línea de Preselección", comodel_name="wms.preselection.line")
    lot_name = fields.Char(string="Lote")
    uxb = fields.Integer(string="UxB")
    qty_demand = fields.Integer(string="Demanda Inicial")
    qty_pending = fields.Integer(string="Pendiente")
    qty_preparation = fields.Integer(string="Preparación")
    qty_done = fields.Integer(string="Preparado")
    qty_invoiced = fields.Integer(string="Facturado")
    available_percent = fields.Float(string="Disponible Preparación")
    is_available = fields.Boolean(string="Disponible Comercial", compute="_compute_is_available", store=True)
    bultos = fields.Float(string="Bultos", compute="_compute_bultos", store=True)
    bultos_available = fields.Float(string="Bultos Disponible")
    category_producto_id = fields.Many2one(
        'product.category',
        string='Categoría Padre',
        compute='_compute_category_producto_id',
        store=True
    )
    availability = fields.Selection([
        ('completed', 'Completado'),
        ('available', 'Disponible'),
        ('partial', 'Parcial'),
        ('arrives_today', 'Llega hoy'),
        ('incoming', 'Por llegar'),
        ('no_stock', 'Sin disponibilidad'),
        ('no_verificado', 'No verificado'),
    ], string="Disponibilidad", default='no_verificado', tracking=True)
    incoming_qty = fields.Integer(string="Und. por llegar")
    incoming_bultos = fields.Float(string="Bultos por llegar")
    incoming_eta = fields.Date(string="Fecha llegada")
    incoming_license = fields.Char(string="Licencia")

    def name_get(self):
        result = []
        for line in self:
            product = line.product_id
            name = product.display_name if product else 'Sin producto'
            # Opcional: mostrar datos útiles
            extra = []
            if hasattr(line, 'qty_demand'):
                extra.append('Demanda: %s' % line.qty_demand)
                
            if hasattr(line, 'uxb'):
                extra.append('UxB: %s' % line.uxb)

            if extra:
                name = '%s | %s' % (name, ' | '.join(extra))
            result.append((line.id, name))
        return result

    @api.model
    def name_search(self, name='', args=None, operator='ilike', limit=100):
        args = args or []

        if not name:
            return super().name_search(
                name=name,
                args=args,
                operator=operator,
                limit=limit
            )

        search_domain = expression.OR([
            [('product_id.name', operator, name)],
            [('product_id.default_code', operator, name)],
            [('product_id.barcode', operator, name)],
        ])

        domain = expression.AND([
            args,
            search_domain,
        ])

        records = self.search(domain, limit=limit)
        return records.name_get()

    @api.model
    def create(self, vals):
        demand = vals.get('qty_demand')
        vals['qty_pending'] = demand
        return super().create(vals)
    

    #--------------------------------------
    #-------------- COMPUTES --------------
    #--------------------------------------

    @api.depends('product_id', 'product_id.categ_id', 'product_id.categ_id.parent_id')
    def _compute_category_producto_id(self):
        for rec in self:
            categ = rec.product_id.categ_id
            while categ and categ.parent_id:
                categ = categ.parent_id
            rec.category_producto_id = categ.id or False

    @api.depends('qty_demand')
    def _compute_is_available(self):
        for record in self:
            if record.qty_demand == 0:
                record.is_available = False
            else:
                record.is_available = True

    @api.depends('qty_demand', 'uxb', 'product_id')
    def _compute_bultos(self):
        for record in self:
            if record.qty_demand > 0 and record.uxb > 0 and record.product_id:
                record.bultos = record.qty_demand / record.uxb
            else:
                record.bultos = 0

    def _get_task_line_sum_by_transfer(self, domain, field_name):
        data = self.env['wms.task.line'].read_group(
            domain=domain,
            fields=['transfer_line_id', '%s:sum' % field_name],
            groupby=['transfer_line_id'],
            lazy=False,
        )

        return {
            row['transfer_line_id'][0]: row.get(field_name, 0) or 0
            for row in data
            if row.get('transfer_line_id')
        }

    def update_qty_pending_done_invoiced(self):
        self.ensure_one()
        if not self.is_available:
            return
        self.update_qty_pending_done_invoiced_batch()

    def update_qty_pending_done_invoiced_batch(self):
        done_states = ['remitido', 'received', 'completed']
        records = self.filtered(lambda r: r.is_available)

        if not records:
            return

        records.flush([
            'is_available',
            'qty_demand',
            'qty_pending',
            'qty_preparation',
            'qty_done',
            'qty_invoiced',
            'state',
            'invoice_state',
        ])

        self.env['wms.task.line'].flush([
            'transfer_line_id',
            'task_id',
            'quantity',
            'quantity_picked',
        ])

        self.env['wms.task'].flush([
            'state_preparation',
            'digip_state',
        ])

        invoice_exists_sql = self._get_task_invoice_exists_sql()

        query = sql.SQL("""
            WITH agg AS (
                SELECT
                    tl.transfer_line_id,

                    SUM(
                        CASE
                            WHEN COALESCE(task.digip_state, '') <> ALL(%s)
                            THEN COALESCE(tl.quantity, 0)
                            ELSE 0
                        END
                    ) AS qty_preparation,

                    SUM(
                        CASE
                            WHEN task.digip_state = ANY(%s)
                            THEN COALESCE(tl.quantity_picked, 0)
                            ELSE 0
                        END
                    ) AS qty_done,

                    SUM(
                        CASE
                            WHEN task.digip_state = ANY(%s)
                            AND {invoice_exists}
                            THEN COALESCE(tl.quantity_picked, 0)
                            ELSE 0
                        END
                    ) AS qty_invoiced

                FROM {task_line_table} tl
                JOIN {task_table} task ON task.id = tl.task_id

                WHERE tl.transfer_line_id = ANY(%s)
                AND COALESCE(task.state_preparation, '') NOT IN ('cancel', 'undone')

                GROUP BY tl.transfer_line_id
            ),
            vals AS (
                SELECT
                    wtl.id,
                    COALESCE(agg.qty_preparation, 0) AS qty_preparation,
                    COALESCE(agg.qty_done, 0) AS qty_done,
                    COALESCE(agg.qty_invoiced, 0) AS qty_invoiced
                FROM {transfer_line_table} wtl
                LEFT JOIN agg ON agg.transfer_line_id = wtl.id
                WHERE wtl.id = ANY(%s)
                AND wtl.is_available IS TRUE
            )
            UPDATE {transfer_line_table} wtl
            SET
                qty_preparation = vals.qty_preparation,
                qty_done = vals.qty_done,
                qty_invoiced = vals.qty_invoiced,
                qty_pending = COALESCE(wtl.qty_demand, 0) - vals.qty_preparation - vals.qty_done,

                state = CASE
                    WHEN COALESCE(wtl.qty_demand, 0) <= 0 THEN 'pending'
                    WHEN vals.qty_done >= COALESCE(wtl.qty_demand, 0) THEN 'done'
                    WHEN vals.qty_preparation > 0 THEN 'preparation'
                    ELSE 'pending'
                END,

                invoice_state = CASE
                    WHEN COALESCE(wtl.qty_demand, 0) <= 0 THEN 'no'
                    WHEN vals.qty_invoiced >= COALESCE(wtl.qty_demand, 0) THEN 'total'
                    WHEN vals.qty_invoiced > 0 THEN 'partial'
                    ELSE 'no'
                END,

                write_uid = %s,
                write_date = NOW()
            FROM vals
            WHERE wtl.id = vals.id
            AND (
                    wtl.qty_preparation IS DISTINCT FROM vals.qty_preparation
                OR wtl.qty_done IS DISTINCT FROM vals.qty_done
                OR wtl.qty_invoiced IS DISTINCT FROM vals.qty_invoiced
                OR wtl.qty_pending IS DISTINCT FROM (
                        COALESCE(wtl.qty_demand, 0) - vals.qty_preparation - vals.qty_done
                    )
                OR wtl.state IS DISTINCT FROM (
                    CASE
                        WHEN COALESCE(wtl.qty_demand, 0) <= 0 THEN 'pending'
                        WHEN vals.qty_done >= COALESCE(wtl.qty_demand, 0) THEN 'done'
                        WHEN vals.qty_preparation > 0 THEN 'preparation'
                        ELSE 'pending'
                    END
                )
                OR wtl.invoice_state IS DISTINCT FROM (
                    CASE
                        WHEN COALESCE(wtl.qty_demand, 0) <= 0 THEN 'no'
                        WHEN vals.qty_invoiced >= COALESCE(wtl.qty_demand, 0) THEN 'total'
                        WHEN vals.qty_invoiced > 0 THEN 'partial'
                        ELSE 'no'
                    END
                )
            )
            RETURNING wtl.id
        """).format(
            transfer_line_table=sql.Identifier(self._table),
            task_line_table=sql.Identifier(self.env['wms.task.line']._table),
            task_table=sql.Identifier(self.env['wms.task']._table),
            invoice_exists=invoice_exists_sql,
        )

        self.env.cr.execute(query, [
            done_states,
            done_states,
            done_states,
            records.ids,
            records.ids,
            self.env.uid,
        ])

        updated_ids = [row[0] for row in self.env.cr.fetchall()]

        if updated_ids:
            self.invalidate_cache(
                fnames=[
                    'qty_pending',
                    'qty_preparation',
                    'qty_done',
                    'qty_invoiced',
                    'state',
                    'invoice_state',
                ],
                ids=updated_ids,
            )


    def _get_task_invoice_exists_sql(self):
        field = self.env['wms.task']._fields.get('invoice_ids')

        if not field:
            return sql.SQL("FALSE")

        invoice_table = self.env[field.comodel_name]._table

        if field.type == 'many2many':
            return sql.SQL("""
                EXISTS (
                    SELECT 1
                    FROM {rel_table} rel
                    JOIN {invoice_table} inv ON inv.id = rel.{invoice_col}
                    WHERE rel.{task_col} = task.id
                    AND inv.state = 'posted'
                )
            """).format(
                rel_table=sql.Identifier(field.relation),
                invoice_table=sql.Identifier(invoice_table),
                task_col=sql.Identifier(field.column1),
                invoice_col=sql.Identifier(field.column2),
            )

        if field.type == 'one2many':
            return sql.SQL("""
                EXISTS (
                    SELECT 1
                    FROM {invoice_table} inv
                    WHERE inv.{inverse_col} = task.id
                    AND inv.state = 'posted'
                )
            """).format(
                invoice_table=sql.Identifier(invoice_table),
                inverse_col=sql.Identifier(field.inverse_name),
            )

        return sql.SQL("FALSE")
                    
    def update_qty_pending(self):
        for record in self:
            if record.qty_pending < 0:
                raise ValidationError(
                    "La cantidad pendiente no puede ser negativa para el producto %s. Pendiente actual: %s"
                    % (
                        record.product_id.default_code or record.product_id.display_name,
                        record.qty_pending,
                    )
                )

    def write(self, vals):
        if 'qty_pending' in vals and vals['qty_pending'] < 0:
            for record in self:
                raise ValidationError(
                    "La cantidad pendiente no puede ser negativa para el producto %s. Pendiente actual: %s"
                    % (
                        record.product_id.default_code or record.product_id.display_name,
                        vals['qty_pending'],
                    )
                )
        return super().write(vals)
    
    def update_availability_sql(self):
        records = self.filtered(lambda r: r.is_available and r.product_id)

        if not records:
            return

        records.flush([
            'product_id',
            'qty_pending',
            'uxb',
            'is_available',
        ])

        self.env['stock.erp'].flush([
            'product_id',
            'fisico_unidades',
            'enviado_digip_unidades',
        ])

        self.env['container'].flush([
            'eta',
            'state',
            'name',
            'license',
            'dispatch_number',
        ])

        self.env['container.line'].flush([
            'container',
            'product_id',
            'quantity_send',
            'quantity_picked',
        ])

        query = sql.SQL("""
            WITH incoming_by_container AS (
                SELECT
                    cl.product_id,
                    c.id AS container_id,
                    c.eta,
                    COALESCE(NULLIF(c.license, ''), NULLIF(c.dispatch_number, ''), c.name, '') AS container_ref,
                    SUM(
                        CASE
                            WHEN COALESCE(cl.quantity_picked, 0) > 0
                                THEN COALESCE(cl.quantity_picked, 0)
                            ELSE COALESCE(cl.quantity_send, 0)
                        END
                    ) AS incoming_qty
                FROM {container_line_table} cl
                JOIN {container_table} c ON c.id = cl.container
                WHERE c.state IN ('draft', 'sent', 'received')
                AND c.eta IS NOT NULL
                AND c.eta >= CURRENT_DATE
                AND cl.product_id IS NOT NULL
                GROUP BY
                    cl.product_id,
                    c.id,
                    c.eta,
                    c.license,
                    c.dispatch_number,
                    c.name
            ),
            incoming_total AS (
                SELECT
                    product_id,
                    SUM(incoming_qty) AS incoming_qty
                FROM incoming_by_container
                GROUP BY product_id
            ),
            next_container AS (
                SELECT DISTINCT ON (product_id)
                    product_id,
                    eta,
                    container_ref
                FROM incoming_by_container
                WHERE incoming_qty > 0
                ORDER BY product_id, eta ASC, container_id ASC
            ),
            stock_available AS (
                SELECT
                    product_id,
                    SUM(
                        GREATEST(
                            COALESCE(fisico_unidades, 0) - COALESCE(enviado_digip_unidades, 0),
                            0
                        )
                    ) AS fisico_qty
                FROM {stock_table}
                WHERE product_id IS NOT NULL
                GROUP BY product_id
            ),
            vals AS (
                SELECT
                    wtl.id,
                    COALESCE(sa.fisico_qty, 0) AS fisico_qty,
                    COALESCE(it.incoming_qty, 0) AS incoming_qty,
                    nc.eta AS incoming_eta,
                    nc.container_ref AS incoming_license,

                    CASE
                        WHEN COALESCE(wtl.uxb, 0) > 0
                            THEN COALESCE(it.incoming_qty, 0)::numeric / wtl.uxb::numeric
                        ELSE 0
                    END AS incoming_bultos,

                    CASE
                        WHEN COALESCE(wtl.qty_pending, 0) > 0
                            THEN LEAST(
                                COALESCE(sa.fisico_qty, 0)::numeric
                                / COALESCE(wtl.qty_pending, 0)::numeric
                                * 100,
                                100
                            )
                        ELSE 0
                    END AS available_percent,

                    CASE
                        WHEN COALESCE(wtl.qty_pending, 0) <= 0
                            THEN 'completed'

                        WHEN COALESCE(wtl.qty_pending, 0) > 0
                        AND (
                            COALESCE(sa.fisico_qty, 0)::numeric
                            / COALESCE(wtl.qty_pending, 0)::numeric
                            * 100
                        ) >= 25
                            THEN 'available'

                        WHEN COALESCE(it.incoming_qty, 0) > 0
                        AND nc.eta = CURRENT_DATE
                            THEN 'arrives_today'

                        WHEN COALESCE(it.incoming_qty, 0) > 0
                            THEN 'incoming'

                        WHEN COALESCE(sa.fisico_qty, 0) > 0
                            THEN 'no_stock'

                        ELSE 'no_stock'
                    END AS availability_value,

                    CASE
                        WHEN COALESCE(wtl.uxb, 0) > 0
                            THEN COALESCE(sa.fisico_qty, 0)::numeric / wtl.uxb::numeric
                        ELSE 0
                    END AS bultos_available

                FROM {transfer_line_table} wtl
                LEFT JOIN stock_available sa ON sa.product_id = wtl.product_id
                LEFT JOIN incoming_total it ON it.product_id = wtl.product_id
                LEFT JOIN next_container nc ON nc.product_id = wtl.product_id
                WHERE wtl.id = ANY(%s)
                AND wtl.is_available IS TRUE
            )
            UPDATE {transfer_line_table} wtl
            SET
                availability = vals.availability_value,
                incoming_qty = vals.incoming_qty,
                incoming_bultos = vals.incoming_bultos,
                incoming_eta = vals.incoming_eta,
                incoming_license = vals.incoming_license,
                available_percent = vals.available_percent,
                bultos_available = vals.bultos_available,
                write_uid = %s,
                write_date = NOW()
            FROM vals
            WHERE wtl.id = vals.id
            AND (
                    wtl.availability IS DISTINCT FROM vals.availability_value
                OR wtl.incoming_qty IS DISTINCT FROM vals.incoming_qty
                OR wtl.incoming_bultos IS DISTINCT FROM vals.incoming_bultos
                OR wtl.incoming_eta IS DISTINCT FROM vals.incoming_eta
                OR wtl.incoming_license IS DISTINCT FROM vals.incoming_license
                OR wtl.available_percent IS DISTINCT FROM vals.available_percent
                OR wtl.bultos_available IS DISTINCT FROM vals.bultos_available
            )
            RETURNING wtl.id
        """).format(
            transfer_line_table=sql.Identifier(self._table),
            stock_table=sql.Identifier(self.env['stock.erp']._table),
            container_table=sql.Identifier(self.env['container']._table),
            container_line_table=sql.Identifier(self.env['container.line']._table),
        )

        self.env.cr.execute(query, [records.ids, self.env.uid])
        updated_ids = [row[0] for row in self.env.cr.fetchall()]

        if updated_ids:
            self.invalidate_cache(
                fnames=[
                    'availability',
                    'incoming_qty',
                    'incoming_bultos',
                    'incoming_eta',
                    'incoming_license',
                    'available_percent',
                    'bultos_available',
                ],
                ids=updated_ids,
            )
            
