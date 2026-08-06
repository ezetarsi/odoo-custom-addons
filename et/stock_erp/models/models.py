from odoo import models, fields, api, _
from odoo.http import request, content_disposition
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from io import BytesIO
from datetime import datetime
from odoo.exceptions import UserError, AccessError
import logging
import math
import requests
from itertools import groupby
from datetime import timedelta

class StockERP(models.Model):
    _name = 'stock.erp'
    _description = 'Stock ERP'
    _inherit = ['mail.thread', 'mail.activity.mixin'] 

    name = fields.Char(compute='_compute_name')
    move_lines = fields.One2many('stock.moves.erp', 'stock_erp')
    #One2many real, no calculado: es el único editable en línea que guarda.
    #move_lines_reserved es compute sin inverse y descarta los cambios.
    move_lines_open = fields.One2many(
        'stock.moves.erp', 'stock_erp', string="Comprometido Pendiente",
        domain=[('state', '=', 'active')],
    )
    qty_to_reassign = fields.Integer(
        string="Unidades a Reasignar", compute="_compute_qty_to_reassign",
        help="Lo que sacaste de las líneas y todavía no repartiste. "
             "Tiene que quedar en cero antes de guardar.",
    )
    move_lines_reserved = fields.One2many('stock.moves.erp', compute="_compute_move_lines_reserved", store=False)
    move_lines_prepared = fields.One2many('stock.moves.erp', compute="_compute_move_lines_prepared", store=False)
    move_lines_delivered = fields.One2many('stock.moves.erp', compute="_compute_move_lines_delivered", store=False)
    product_id = fields.Many2one('product.product', string='Producto', required=True, tracking=True)
    product_code = fields.Char(string="Código", compute="_compute_product_info", store=True, tracking=True)
    product_name = fields.Char(string='Producto', compute="_compute_product_info", store=True, tracking=True)
    product_brand_id = fields.Many2one('product.brand', string='Marca', related='product_id.product_brand_id', store=True)
    product_category = fields.Many2one('product.category', string="Categoría", compute="_compute_category_id", store=True)
    uxb = fields.Integer('UxB', default=0)

    fisico_unidades = fields.Integer('Físico Unidades', tracking=True)
    enviado_digip_unidades = fields.Integer('Enviado a Digip', tracking=True)
    enelagua_unidades = fields.Integer('En el Agua Unidades', tracking=True)
    total_unidades = fields.Integer('Total Unidades', compute="_compute_total", store=True, tracking=True)
    comprometido_unidades = fields.Integer('Comprometido Unidades', store=True, tracking=True)
    disponible_unidades = fields.Float('Disponible Unidades', digits=(99,0), compute="_compute_disponible_unidades", store=True, tracking=True)
    entregable_unidades = fields.Integer('Entregable Unidades', tracking=True)
    comprado_unidades = fields.Integer('Comprado Unidades', tracking=True)
    entrante_unidades = fields.Integer('Entrante Unidades', tracking=True)
    salable_physical_unidades = fields.Integer('Fisico Vendible', compute="_compute_fisico_vendible", store=True, tracking=True)
    oversold = fields.Integer(string="Sobrevendido", compute="_compute_oversold", tracking=True)
    fisico_bultos = fields.Float('Físico Bultos', compute="_compute_fisico_bultos", store=True, tracking=True)
    enelagua_bultos = fields.Float('En el Agua Bultos', compute="_compute_enelagua_bultos", store=True, tracking=True)    
    total_bultos = fields.Float('Total Bultos', compute="_compute_total", store=True, tracking=True)
    comprometido_bultos = fields.Float('Comprometido Bultos', compute="_compute_comprometido_bultos", store=True, tracking=True)
    disponible_bultos = fields.Float('Disponible Bultos', compute="_compute_disponible_bultos", store=True, tracking=True)
    entregable_bultos = fields.Float('Entregable Bultos', compute="_compute_entregable_bultos", store=True, tracking=True)
    comprado_bultos = fields.Float('Comprado Bultos', compute="_compute_comprado_bultos", store=True, tracking=True)
    entrante_bultos = fields.Float('Entrante Bultos', compute="_compute_entrante_bultos", store=True, tracking=True)
    entrante_fecha = fields.Date('ETA', tracking=True)
    entrante_licencia = fields.Char('Licencia', tracking=True)
    digip_unidades = fields.Integer('Digip Unidades', tracking=True)
    pdl = fields.Float(string="Precio de Lista", tracking=True)
    valor = fields.Float(string="Valor", tracking=True)

    # --- NUEVO: umbral y alertas ---
    stock_limit_unidades = fields.Float(
        string='Límite de stock',
        digits=(99, 0),
        default=0,
        tracking=True,
        help="Si Disponible Unidades baja de este valor, dispara alerta."
    )

    alert_group_id = fields.Many2one(
        'res.groups',
        string='Grupo a notificar',
        tracking=True,
        help="Usuarios de este grupo recibirán mail + actividad interna."
    )

    below_limit = fields.Boolean(
        string='Stock bajo límite',
        compute='_compute_below_limit',
        store=True,
        index=True
    )

    alert_sent = fields.Boolean(
        string='Alerta enviada',
        default=False,
        copy=False,
        index=True
    )

    last_alert_sent = fields.Datetime(
        string='Última alerta',
        copy=False
    )

    def calculate_stock_value(self):
        for record in self:
            if record.fisico_unidades > 0:
                pricelist = self.env['product.pricelist.item'].search([('pricelist_id', '=', 45), ('product_tmpl_id','=', record.product_id.product_tmpl_id.id)], limit=1)
                
                if pricelist:
                    record.pdl = pricelist.fixed_price

                record.valor = record.pdl * record.fisico_unidades

    def update_cantidad_entregada_line(self):
        for record in self:
            if record.move_lines_reserved:
                for line in record.move_lines_reserved:
                    lineas_entregadas = self.env['stock.moves.erp'].search([
                        ('sale_line_id', '=', line.sale_line_id.id),
                        ('type', '=', 'delivery')])
                    if lineas_entregadas:
                        total_entregado = sum(lineas_entregadas.mapped('quantity'))
                        line.write({'quantity_delivered': total_entregado})
                    else:
                        line.write({'quantity_delivered': 0})
    
    def _action_update_cantidad_entregada_line(self):
        self.update_cantidad_entregada_line()
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Listo',
                'message': 'Se recalcularon las entregas (reserve/preparation) desde las deliveries.',
                'type': 'success',
                'sticky': False,
            }
        }
    
    def corregir_comprometido_total(self):
        for record in self:
            record.comprometido_unidades = 0
            record.oversold = 0
            for line in record.move_lines_reserved:
                if line.is_compromised:
                    record.comprometido_unidades += line.quantity_compromising
                elif not line.is_compromised and line.quantity_delivered == 0:
                    record.oversold += line.quantity

    def update_comprometido_line(self):
        for record in self:
            if record.move_lines_reserved:
                for line in record.move_lines_reserved:
                    if line.sale_line_id.product_uom_qty != line.quantity:
                        line.write({'quantity': line.sale_line_id.product_uom_qty})
    
    def _action_update_comprometido_line(self):
        self.update_comprometido_line()
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Listo',
                'message': 'Se actualizaron las líneas comprometidas desde las órdenes de venta.',
                'type': 'success',
                'sticky': False,
            }
        }

    def update_digip_stock(self):

        stock_digip = self.get_digip_stock()        
        
        for record in stock_digip:
            stock_erp = self.env['stock.erp'].search([('product_id.default_code', '=', record['codigo'])], limit=1)
            if stock_erp:
                stock_digip = record['stock']['disponible'] + record['stock']['enPreparacion'] + record['stock']['bloqueados'] 
                stock_erp.digip_unidades = stock_digip

                
    def update_stock_fisico(self):

        stock_digip = self.get_digip_stock()        
        
        for record in stock_digip:
            stock_erp = self.env['stock.erp'].search([('product_id.default_code', '=', record['codigo'])], limit=1)
            if stock_erp:
                stock_digip = record['stock']['disponible'] + record['stock']['enPreparacion'] + record['stock']['bloqueados'] 
                stock_erp.digip_unidades = stock_digip
                stock_erp.fisico_unidades = stock_digip


    def action_update_comprometido_unidades(self):
        self.ensure_one()
        self.update_comprometido_unidades_stock()
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Listo',
                'message': 'Se actualizaron las unidades comprometidas de los productos.',
                'type': 'success',
                'sticky': False,
            }
        }
    
    def update_comprometido_unidades_stock(self):
        stocks_erp = self.env['stock.erp'].search([])
        for stock_erp in stocks_erp:
            lines = stock_erp.move_lines_reserved.filtered(lambda l: l.sale_line_id)
            comprometido_unidades = sum(lines.mapped('quantity')) if lines else 0.0
            stock_erp.write({'comprometido_unidades': comprometido_unidades})

    def create_initial_products(self):

        stock_digip = self.get_digip_stock()
        stock_erp = self.env['stock.erp']
        vals_list = []

        for record in stock_digip:
            product_id = self.env['product.product'].search([('default_code', '=', record['codigo'])], limit=1)
            if product_id:
                uxb = self.get_uxb(product_id.product_tmpl_id)
                vals = {
                    'product_id': product_id.id,
                    'uxb': uxb,
                    'fisico_unidades': record['stock']['disponible']
                }
                vals_list.append(vals)
        stock_erp.create(vals_list)
    

    def get_digip_stock(self):
        headers = {}
        
        url = self.env['ir.config_parameter'].sudo().get_param('digipwms-v2.url')
        headers["x-api-key"] = self.env['ir.config_parameter'].sudo().get_param('digipwms.key')
        response = requests.get(f'{url}/v2/Stock/Tipo', headers=headers)

        if response.status_code == 200:
            products = response.json()
            if products:
                return products

        elif response.status_code == 400:
            raise UserError('ERROR: 400 BAD REQUEST. Avise a su administrador de sistema.')
        elif response.status_code == 404:
            raise UserError('ERROR: 404 NOT FOUND. Avise a su administrador de sistema.')
        elif response.status_code == 500:
            raise UserError('ERROR: 500 INTERNAL SERVER ERROR. Avise a su administrador de sistema. Probablemente alguno de los productos no se encuentra creado en Digip.')     
    

    def get_stock_wms(self):
        for record in self:
            stock_wms = self.env['stock.wms'].search([('product_id', '=', record.product_id.id)], limit=1)

            if stock_wms:
                record.fisico_unidades = stock_wms.fisico_unidades


    def update_uxb(self):
        for record in self:
            if record.product_id.product_tmpl_id.packaging_ids:
                record.uxb = record.product_id.product_tmpl_id.packaging_ids[0].qty

    def get_uxb(self, product_product_id):
        product_id = self.env['product.template'].browse(product_product_id.id)

        if product_id:
            if product_id.packaging_ids:
                return product_id.packaging_ids[0].qty
            
    def increase_fisico_unidades(self, quantity):
        for record in self:
            record.fisico_unidades += quantity


    def increase_enelagua_unidades(self, quantity):
        for record in self:
            record.enelagua_unidades += quantity
    
    
    def increase_comprometido_unidades(self, quantity):
        for record in self:
            record.comprometido_unidades += quantity


    def increase_entregable_unidades(self, quantity):
        for record in self:
            record.entregable_unidades += quantity


    def decrease_fisico_unidades(self, quantity):
        for record in self:
            if quantity <= record.fisico_unidades:
                record.fisico_unidades -= quantity
            else:
                record.fisico_unidades = 0
                
            
            
    def decrease_comprometido_unidades(self, quantity):
        for record in self:
            if quantity <= record.comprometido_unidades:
                record.comprometido_unidades -= quantity
            else:
                record.comprometido_unidades = 0 
                # raise UserError(f'Para el producto: [{record.product_id.default_code}] {record.product_id.name}, tiene {record.comprometido_unidades} unidades comprometidas y quiere liberar {quantity} unidades. El resultado no puede ser negativo')


    def decrease_entregable_unidades(self, quantity):
        for record in self:
            if quantity <= record.entregable_unidades:
                record.entregable_unidades -= quantity
            else: 
                record.entregable_unidades = 0
                


    #####  COMPUTE METHODS #####

    @api.depends('fisico_unidades', 'comprometido_unidades')
    def _compute_fisico_vendible(self):
        for record in self:
            # Físico Vendible = Físico Unidades - Comprometido Unidades
            record.salable_physical_unidades = record.fisico_unidades - record.comprometido_unidades


    @api.depends('product_id')
    def _compute_product_info(self):
        for record in self:
            if record.product_id:
                record.product_code = record.product_id.default_code
                record.product_name = record.product_id.name
            
    @api.depends('move_lines_open.quantity')
    def _compute_qty_to_reassign(self):
        """
        Diferencia entre lo que pide la venta y lo que dice el movimiento.

        Mientras se edita el tree la línea de venta todavía tiene la cantidad
        vieja, así que la resta muestra lo que se sacó y falta reasignar. Al
        guardar, la venta se actualiza y el contador vuelve a cero.
        """
        for record in self:
            pending = 0
            for move in record.move_lines_open:
                if move.sale_line_id:
                    pending += (move.sale_line_id.product_uom_qty - move.quantity)
            record.qty_to_reassign = pending

    def recompute_delivery_state(self):
        """Recalcula comprometido actual, flag y estado del histórico."""
        moves = self.mapped('move_lines')
        if moves:
            moves._sync_compromised_amounts()

    @api.depends('move_lines')
    def _compute_move_lines_reserved(self):
        for record in self:
            record.move_lines_reserved = record.move_lines.filtered(lambda move: move.quantity > 0 and move.quantity > move.quantity_delivered and move.state == 'active')


    @api.depends('move_lines')
    def _compute_move_lines_prepared(self):
        for record in self:
            record.move_lines_prepared = record.move_lines.filtered(lambda l: l.type == 'preparation')
            
    
    @api.depends('move_lines')
    def _compute_move_lines_delivered(self):
        for record in self:
            record.move_lines_delivered = record.move_lines.filtered(lambda l: l.quantity > 0 and l.quantity_delivered >= l.quantity)


    @api.depends('product_id')
    def _compute_name(self):
        for record in self:
            if record.product_id:
                record.name = record.product_id.name
            else: record.name = record.id


    @api.depends('fisico_unidades', 'enelagua_unidades', 'comprometido_unidades')
    def _compute_disponible_unidades(self):
        for record in self:
            record.disponible_unidades = record.fisico_unidades + record.enelagua_unidades - record.comprometido_unidades


    @api.depends('move_lines.quantity', 'move_lines.is_compromised')
    def _compute_oversold(self):
        for record in self:
            if record.move_lines:
                not_compromised = record.move_lines.filtered(lambda move: not move.is_compromised)
                record.oversold = sum(not_compromised.mapped('quantity'))
            else:
                record.oversold = 0

    @api.depends('product_id')
    def _compute_category_id(self):
        for record in self:
            if record.product_id:
                record.product_category = record.product_id.categ_id.parent_id.id

    @api.depends('fisico_unidades', 'uxb')
    def _compute_fisico_bultos(self):
        for record in self:
            if record.uxb:
                record.fisico_bultos = record.fisico_unidades / record.uxb
            else: record.fisico_bultos = 0
    
    
    @api.depends('enelagua_unidades', 'uxb')
    def _compute_enelagua_bultos(self):
        for record in self:
            if record.uxb:
                record.enelagua_bultos = record.enelagua_unidades / record.uxb
            else: record.enelagua_bultos = 0
    

    @api.depends('fisico_unidades', 'enelagua_unidades')
    def _compute_total(self):
        for record in self:
            record.total_unidades = record.fisico_unidades + record.enelagua_unidades

            if record.uxb:
                record.total_bultos = record.total_unidades / record.uxb
            else: record.total_bultos = 0
  
    
    @api.depends('comprometido_unidades')
    def _compute_comprometido_bultos(self):
        for record in self:
            if record.uxb:
                record.comprometido_bultos = record.comprometido_unidades / record.uxb
            else: record.comprometido_bultos = 0
    

    @api.depends('disponible_unidades')
    def _compute_disponible_bultos(self):
        for record in self:
            if record.uxb:
                record.disponible_bultos = record.disponible_unidades / record.uxb
            else: record.disponible_bultos = 0
    

    @api.depends('comprado_unidades')
    def _compute_comprado_bultos(self):
        for record in self:
            if record.uxb:
                record.comprado_bultos = record.comprado_unidades / record.uxb
            else: record.comprado_bultos = 0

    
    @api.depends('entregable_unidades')
    def _compute_entregable_bultos(self):
        for record in self:
            if record.uxb:
                record.entregable_bultos = record.entregable_unidades / record.uxb
            else: record.entregable_bultos = 0


    @api.depends('entrante_unidades')
    def _compute_entrante_bultos(self):
        for record in self:
            if record.uxb:
                record.entrante_bultos = record.entrante_unidades / record.uxb
            else: record.entrante_bultos = 0


    ##### DEBUG METHODS #####

    def set_to_zero(self):
        self.fisico_unidades = 0


    @api.depends('disponible_unidades', 'stock_limit_unidades')
    def _compute_below_limit(self):
        for rec in self:
            limit_val = rec.stock_limit_unidades or 0
            rec.below_limit = bool(limit_val > 0 and (rec.disponible_unidades or 0) < limit_val)
            rec.alert_sent = rec.alert_sent if rec.below_limit else False  # resetea alerta si ya no está bajo límite

    def _get_alert_users(self):
        """Usuarios a notificar."""
        self.ensure_one()
        group = self.env.ref('stock_erp.group_alert_stock', raise_if_not_found=False)
        if not group:
            return self.env['res.users']
        return group.users.filtered(lambda u: u.active)

    def _build_alert_email_to(self, users):
        """Arma email_to con los emails de los usuarios del grupo."""
        emails = []
        for u in users:
            if u.login and '@' in u.login:
                emails.append(u.login.strip())
        # dedupe manteniendo orden
        seen = set()
        uniq = []
        for e in emails:
            if e and e not in seen:
                uniq.append(e)
                seen.add(e)
        return ",".join(uniq)

    @api.model
    def _cron_stock_limit_alerts(self):
        """
        Cron: envía mail + crea actividades internas para stock bajo el límite.
        Evita spam usando alert_sent, y lo resetea al recuperar stock.
        """
        # 1) reset: si recuperó stock, habilito futuras alertas
        recovered = self.search([('alert_sent', '=', True), ('below_limit', '=', False)])
        if recovered:
            recovered.write({'alert_sent': False})

        # 2) candidatos a alertar
        records = self.search([
            ('below_limit', '=', True),
            ('alert_sent', '=', False),
            ('stock_limit_unidades', '>', 0),
        ])

        if not records:
            return True

        template = self.env.ref('stock_erp.mail_template_stock_erp_below_limit_small', raise_if_not_found=False)
        todo_type = self.env.ref('mail.mail_activity_data_todo', raise_if_not_found=False)

        now = fields.Datetime.now()

        for rec in records:
            users = rec._get_alert_users()
            if not users:
                # si no hay grupo o no hay usuarios, marcá o dejalo sin marcar según tu preferencia
                continue

            # --- A) correo ---
            email_to = rec._build_alert_email_to(users)
            if template and email_to:
                template.send_mail(
                    rec.id,
                    force_send=True,
                    email_values={'email_to': email_to}
                )

            # --- B) alerta interna (Actividades) ---
            if todo_type:
                for user in users:
                    # opcional: evitar duplicadas si ya hay una actividad abierta igual
                    existing = self.env['mail.activity'].search([
                        ('res_model', '=', rec._name),
                        ('res_id', '=', rec.id),
                        ('user_id', '=', user.id),
                        ('activity_type_id', '=', todo_type.id),
                        ('state', '=', 'planned'),
                    ], limit=1)
                    if not existing:
                        self.env['mail.activity'].create({
                            'activity_type_id': todo_type.id,
                            'res_model_id': self.env['ir.model']._get_id(rec._name),
                            'res_id': rec.id,
                            'user_id': user.id,
                            'summary': _('Stock bajo límite'),
                            'note': _(
                                'Producto: %s\nDisponible: %s\nLímite: %s'
                            ) % (rec.product_id.display_name, rec.disponible_unidades, rec.stock_limit_unidades),
                            'date_deadline': fields.Date.today(),
                        })

            # --- C) mensaje en chatter (visible en el registro) ---
            rec.message_post(
                body=_(
                    "<b>Alerta de stock</b><br/>"
                    "Producto: %s<br/>"
                    "Disponible: %s<br/>"
                    "Límite: %s"
                ) % (rec.product_id.display_name, rec.disponible_unidades, rec.stock_limit_unidades),
                subtype_xmlid='mail.mt_note'
            )

            # --- D) marcar como alertado ---
            rec.write({'alert_sent': True, 'last_alert_sent': now})

        return True

    def unlink(self):
        for record in self:
            if record.move_lines:
                raise UserError('No se puede eliminar stock ERP, porque tiene movimientos.')
        return super().unlink()
    
    def update_state_digip(self):
        for record in self:
            for line in record.move_lines_reserved:
                line.digip = 'no'
                task_lines = False
                if line.sale_line_id:
                    task_lines = self.env['wms.task.line'].search([('sale_line_id', '=', line.sale_line_id.id), 
                                                                ('task_id', '!=', False), 
                                                                ('task_id.digip_state', '!=', 'no'), 
                                                                ('task_id.state_preparation', 'not in', ('undone', 'cancel'))], limit=1)
                
                #if line.preselection_line_id:
                #  task_lines = env['wms.task.line'].search([('preselection_line_id', '=', line.preselection_line_id.id), ('task_id', '!=', False)])
                
                if task_lines:
                    task = task_lines.task_id
                    if task.digip_state in ('sent', 'pending', 'preparation'):
                        line.digip = 'sent'
                        line.task_id = task.id
                    elif task.digip_state in ('received', 'remitido', 'completed'):
                        if task_lines.quantity_picked == '0':
                            line.digip = 'no'
                            line.task_id = False
                        else:
                            line.digip = 'sent'
                            line.task_id = task.id
                else:
                    line.task_id = False
                    
    def update_send_quantity_digip(self):
        for record in self:
            record.enviado_digip_unidades = 0
            task_lines = False
            for line in record.move_lines_reserved:
                if line.sale_line_id:
                    task_lines = self.env['wms.task.line'].search([('sale_line_id', '=', line.sale_line_id.id), 
                                                                ('task_id.digip_state', '=', 'sent'),
                                                                ('task_id.state_preparation', 'not in', ('undone', 'cancel'))])
                
                if line.preselection_line_id:
                    task_lines = self.env['wms.task.line'].search([('preselection_line_id', '=', line.preselection_line_id.id),
                                                                ('task_digip_state', '=', 'sent'),
                                                                ('task_id.state_preparation', 'not in', ('undone', 'cancel'))])
                
                if task_lines:
                    qty_sent = 0
                    for task_line in task_lines:
                        if task_line.task_id.digip_state == 'sent':
                            qty_sent += task_line.quantity
                    record.enviado_digip_unidades += qty_sent    
                    
    def update_quantity_delivered(self):
        for record in self:
            for line in record.move_lines:
                line.quantity_delivered = 0
                if line.sale_id:
                    task_line = self.env['wms.task.line'].search([('sale_line_id', '=', line.sale_line_id.id),
                                                                ('task_id.state_preparation', 'not in', ('undone', 'cancel'))])
                if line.preselection_id:
                    task_line = self.env['wms.task.line'].search([('preselection_line_id', '=', line.preselection_line_id.id),
                                                                ('task_id.state_preparation', 'not in', ('undone', 'cancel'))])
                
                aux = 0
                if task_line:
                    for tline in task_line:
                        aux += tline.quantity_picked
                
                line.quantity_delivered = aux
                line.quantity_compromising = line.quantity - line.quantity_delivered
                if line.quantity_delivered >= line.quantity:
                    line.is_compromised = False

    

class StockPickingInherit(models.Model):
    _inherit = 'stock.picking'


    def anular_envio(self):
        for record in self:
            if record.state == 'done':
                raise UserError('No se puede anular el envío a Digip porque la trasnferencia está validada.')
            
            record.state_wms = 'no'
            record.codigo_wms = ''

            if record.picking_type_code == 'outgoing':
                record.cancel_preparation()


    def cancel_preparation(self):
        for record in self:

            if record.move_ids_without_package:
                for move in record.move_ids_without_package:
                    default_code = move.product_id.default_code

                    if default_code:
                        if default_code.startswith('9'):
                            search_code = default_code[1:]
                        else:
                            search_code = default_code

                    product_id = self.env['product.product'].search([('default_code', '=', search_code)], limit=1)
                    stock_moves_erp = self.env['stock.moves.erp'].search([('sale_id', '=', record.sale_id.id), ('product_id', '=', product_id.id), ('type', '=', 'preparation')], limit=1)

                    if stock_moves_erp:
                        stock_moves_erp.undo_preparation()
                    #else:
                    #    raise UserError('No se encontró movimiento de stock para anular')

        


    def enviar(self):
        for record in self:                

            record.update_availability()

            if record.move_ids_without_package:
                for move in record.move_ids_without_package:
                    if move.product_available_percent == 0:
                        raise UserError(f'No se puede enviar a Digip. El producto: [{move.product_id.default_code}]{move.product_id.name} no tiene disponibilidad')

            res = super().enviar()
            

            for move in record.move_ids_without_package:
                vals = {}

                default_code = move.product_id.default_code

                if default_code:
                    if default_code.startswith('9'):
                        search_code = default_code[1:]
                    else:
                        search_code = default_code

                    product_id = self.env['product.product'].search([
                        ('default_code', '=', default_code)
                    ], limit=1)

                    stock_erp = self.env['stock.erp'].search([
                        ('product_id.default_code', '=', search_code)
                    ], limit=1)

                
                vals['stock_erp'] = stock_erp.id
                vals['picking_id'] = record.id
                vals['sale_id'] = record.sale_id.id
                vals['sale_line_id'] = move.sale_line_id.id
                vals['partner_id'] = record.sale_id.partner_id.id
                vals['product_id'] = product_id.id
                vals['quantity'] = move.product_uom_qty
                vals['uxb'] = move.product_packaging_id.qty or ''
                vals['bultos'] = move.product_packaging_qty
                vals['type'] = 'preparation'

                self.env['stock.moves.erp'].create(vals)
        

    def enviar_recepcion(self):
        for record in self:
            if not record.container:
                raise UserError('No se puede enviar a Digip porque el campo "Contenedor" está vacío.')
            res = super().enviar_recepcion()
    
    def action_cancel(self):
        for record in self:
            if record.state_wms != 'no':
                raise UserError('No se puede cancelar la transferencia porque el pedido está enviado a Digip.')
            
            if record.move_ids_without_package:
                for move in record.move_ids_without_package:
                    stock_moves_erp = self.env['stock.moves.erp'].search([('sale_line_id', '=', move.sale_line_id.id), ('type', '=', 'reserve')], limit=1)
                    if stock_moves_erp:
                        record.cancel_sale_line(stock_moves_erp, move)
                record.state = 'cancel'
            else:
                record.state = 'cancel'
            
    def cancel_sale_line(self, stock_moves_erp, picking_move):
        if stock_moves_erp.sale_line_id:
            if stock_moves_erp.sale_line_id.qty_delivered > 0:
                if  stock_moves_erp.sale_line_id.product_uom_qty >= (stock_moves_erp.sale_line_id.qty_delivered + picking_move.product_uom_qty):
                    stock_moves_erp.sale_line_id.product_uom_qty -= picking_move.product_uom_qty
                else:
                    raise UserError(f"No se puede borrar la línea de venta {stock_moves_erp.sale_line_id.name} porque ya tiene cantidades entregadas.")
            else:    
                stock_moves_erp.sale_line_id.product_uom_qty = 0
                stock_moves_erp.sale_line_id.is_cancelled = True
