from odoo import models, fields, api, _
from odoo.exceptions import AccessError, UserError, ValidationError


class WMSPreselection(models.Model):
    _name = 'wms.preselection'

    name = fields.Char(string="Nombre")
    date = fields.Date(string="Fecha Pedido")
    partner_id = fields.Many2one(string="Cliente", comodel_name="res.partner")
    line_ids = fields.One2many(string="Líneas de Preselección", comodel_name="wms.preselection.line", inverse_name="preselection_id")
    transfer_id = fields.Many2one(string="Transferencia", comodel_name="wms.transfer")
    sale_ids = fields.One2many(string="Pedidos de Venta", comodel_name="sale.order", inverse_name="preselection_id")
    item_ids = fields.Many2many(string="Rubros", comodel_name="product.category", compute="_compute_item_ids", store=True)
    bultos_count = fields.Float(string="Bultos Totales", compute="_compute_bultos_count", store=True)
    lines_count = fields.Integer(string="Cantidad Líneas", compute="_compute_lines_count", store=True)
    state = fields.Selection(string="Estado", selection=[
        ('draft', 'Borrador'),
        ('confirmed', 'Confirmado'),
        ('cancel', 'Cancelado'),
        ('closed', 'Cerrado')
    ], default='draft')
    product_ids = fields.Many2many(
        comodel_name='product.product',
        string='Productos',
        compute='_compute_product_ids',
        store=True    
    )

    @api.model
    def create(self, vals):
        if vals.get('name', 'New') in (False, 'New', '/'):
            vals['name'] = self.env['ir.sequence'].next_by_code('wms.preselection') or 'New'


        return super().create(vals)


    @api.depends('line_ids.product_id')
    def _compute_product_ids(self):
        for record in self:
            record.product_ids = record.line_ids.mapped('product_id')


    @api.depends('line_ids.product_id')
    def _compute_items_ids(self):
        for record in self:
            if record.line_ids:
                items = record.line_ids.mapped('product_id.categ_id.parent_id')
                items = items.filtered(lambda c: c and c.id).ids
                record.items_ids = [(6, 0, items)]
            else:
                record.items_ids = [(5, 0, 0)]

    
    @api.depends('line_ids')
    def _compute_bultos_count(self):
        for record in self:
            if record.line_ids:
                record.bultos_count = sum(record.line_ids.mapped('bultos'))

    @api.depends('line_ids')
    def _compute_lines_count(self):
        for record in self:
            if record.line_ids:
                record.lines_count = len(record.line_ids)


    def action_open_wms_transfer(self):
        self.ensure_one()
        if not self.transfer_id:
            raise UserError(_("No hay una Transferencia asociada."))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Transferencia WMS'),
            'res_model': 'wms.transfer',
            'view_mode': 'form',
            'res_id': self.transfer_id.id,
            'target': 'current',
        }
    

    def action_confirm(self):
        for record in self:          

            ### TRANSFER CREATION
            if record.transfer_id:
                continue

            if record.state != 'draft':
                continue

            transfer_vals = {
                'operation_type':'internal',
                'partner_id':record.partner_id.id,
                'partner_address_id': record.partner_id.id,
                'state': 'pending',
            }

            transfer_id = self.env['wms.transfer'].create(transfer_vals)
            transfer_lines_list = []
            
            for line in record.line_ids:
                   
               if line.product_id:
                   transfer_line = {
                       'transfer_id': transfer_id.id,
                       'preselection_line_id': line.id,
                       'product_id': line.product_id.id,
                       'state': 'pending',
                       'invoice_state': 'no',
                       'uxb': line.uxb_client,
                       'qty_demand': line.quantity,
                    }

                   transfer_lines_list.append(transfer_line)
            
            created_lines = self.env['wms.transfer.line'].create(transfer_lines_list)
            record.transfer_id = transfer_id.id
            created_lines.update_availability_sql()
            record.state = 'confirmed'


class WMSPreselectionLine(models.Model):
    _name = 'wms.preselection.line'

    preselection_id = fields.Many2one(string="Preselección", comodel_name="wms.preselection")
    product_id = fields.Many2one(string="Producto", comodel_name="product.product")
    bultos = fields.Float(string="Bultos", compute="_compute_bultos", store=True)
    uxb = fields.Integer(string="UxB")
    uxb_client = fields.Integer(string="UxB Solicitada")
    quantity = fields.Integer(string="Demanda")
    quantity_ordered = fields.Integer(string="Pedido")

    is_available = fields.Boolean(string='Disponible', store=True, default=False)
    is_cancelled = fields.Boolean(default=False)
    is_compromised = fields.Boolean(default=False)
    disponible_unidades = fields.Integer(string="Disponible")


    def update_disponible_unidades(self):
        for record in self:
            stock_erp = self.env['stock.erp'].search([('product_id', '=', record.product_id.id)], limit=1)
            if stock_erp:
                record.disponible_unidades = stock_erp.disponible_unidades


    def create_stock_move_erp(self):
        for record in self:            

            vals = {}

            stock_erp = self.env['stock.erp'].search([
                ('product_id', '=', record.product_id.id)
            ], limit=1)
            if not stock_erp:
                raise UserError(f'No se encontró el producto en stock ERP para comprometer. Código: [{record.product_id.default_code}] {record.product_id.name}')

            #VERIFCAR SI YA EXISTE UNA LINEA YA CREADA Y RESERVADA PARA ESTA LÍNEA DE PEDIDO, SI EXISTE NO CREAR OTRA, SOLO RESEVAR DE ESA
            stock_move_erp = self.env['stock.moves.erp'].search([('preselection_line_id', '=', record.id), ('type', '=', 'reserve')], limit=1)
            
            if stock_move_erp:
                if stock_move_erp.product_id.id != record.product_id.id:
                    raise UserError('No se puede cambiar el producto de una línea ya comprometida.')
                else:
                    stock_move_erp.write({
                        'quantity': record.quantity,
                        'uxb': record.uxb,
                    })
            else:
                vals['stock_erp'] = stock_erp.id
                vals['preselection_id'] = record.preselection_id.id
                vals['preselection_line_id'] = record.id
                vals['partner_id'] = record.preselection_id.partner_id.id
                vals['product_id'] = record.product_id.id
                vals['quantity'] = record.quantity
                vals['uxb'] = record.uxb
                vals['type'] = 'reserve'
                self.env['stock.moves.erp'].create(vals)


    @api.onchange('product_id')
    def _onchange_product(self):
        for record in self:
            if record.product_id:
                stock_erp = self.env['stock.erp'].search([('product_id', '=', record.product_id.id)], limit=1)
                if stock_erp:
                    record.disponible_unidades = stock_erp.disponible_unidades
                    if record.disponible_unidades >= record.quantity:
                        record.is_available = True

                stock_move_erp = self.env['stock.moves.erp'].search([('preselection_line_id', '=', record.id), ('type', '=', 'reserve')], limit=1)
                if stock_move_erp:
                    if stock_move_erp.product_id.id != record.product_id.id:
                        raise UserError('No se puede cambiar el producto de una línea ya comprometida.')

    def _get_transfer_line(self):
        self.ensure_one()

        transfer = self.preselection_id.transfer_id
        if not transfer or not self.product_id:
            return self.env['wms.transfer.line']

        return self.env['wms.transfer.line'].search([
            ('transfer_id', '=', transfer.id),
            ('product_id', '=', self.product_id.id),
        ], limit=1)


    def _prepare_transfer_line_create_vals(self):
        self.ensure_one()

        return {
            'transfer_id': self.preselection_id.transfer_id.id,
            'preselection_line_id': self.id,
            'product_id': self.product_id.id,
            'name': self.product_id.display_name,
            'uxb': self.uxb,
            'qty_demand': self.quantity,
            'qty_pending': self.quantity,
            'state': 'pending',
        }


    def _sync_transfer_line(self, old_qty_map=None):
        """
        old_qty_map: dict opcional {preselection_line_id: old_quantity}
        Si existe la línea de transferencia:
          - actualiza qty_demand
          - ajusta qty_pending según la diferencia de demanda
        Si no existe:
          - la crea
        """
        TransferLine = self.env['wms.transfer.line']

        for line in self:
            transfer = line.preselection_id.transfer_id
            if not transfer or not line.product_id:
                continue

            transfer_line = line._get_transfer_line()

            if not transfer_line:
                TransferLine.create(line._prepare_transfer_line_create_vals())
                continue

            old_qty = old_qty_map.get(line.id, transfer_line.qty_demand) if old_qty_map else transfer_line.qty_demand
            new_qty = line.quantity
            diff = new_qty - old_qty

            new_pending = transfer_line.qty_pending + diff
            if new_pending < 0:
                new_pending = 0


            transfer_line.write({
                'name': line.product_id.display_name,
                'uxb': line.uxb,
                'qty_demand': new_qty,
                'qty_pending': new_pending,
            })


    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records._sync_transfer_line()
        for record in records:
            record.create_stock_move_erp()        
            record.update_disponible_unidades()
        return records


    def write(self, vals):
        old_data = {
            line.id: {
                'transfer_id': line.preselection_id.transfer_id.id if line.preselection_id and line.preselection_id.transfer_id else False,
                'product_id': line.product_id.id,
                'quantity': line.quantity,
            }
            for line in self
        }

        res = super().write(vals)

        # sincroniza la combinación nueva, ajustando qty_pending por diferencia
        self._sync_transfer_line(
            old_qty_map={line_id: data['quantity'] for line_id, data in old_data.items()}
        )

        # si cambió producto o preselección, eliminar línea vieja
        if 'product_id' in vals or 'preselection_id' in vals:
            TransferLine = self.env['wms.transfer.line']

            for line in self:
                old_transfer_id = old_data[line.id]['transfer_id']
                old_product_id = old_data[line.id]['product_id']

                new_transfer_id = line.preselection_id.transfer_id.id if line.preselection_id and line.preselection_id.transfer_id else False
                new_product_id = line.product_id.id

                if (
                    old_transfer_id
                    and old_product_id
                    and (
                        old_transfer_id != new_transfer_id
                        or old_product_id != new_product_id
                    )
                ):
                    old_transfer_line = TransferLine.search([
                        ('transfer_id', '=', old_transfer_id),
                        ('product_id', '=', old_product_id),
                    ], limit=1)

                    if old_transfer_line:
                        old_transfer_line.unlink()

        return res


    def unlink(self):
        TransferLine = self.env['wms.transfer.line']

        lines_to_delete = []
        for line in self:
            transfer = line.preselection_id.transfer_id
            if transfer and line.product_id:
                lines_to_delete.append((
                    transfer.id,
                    line.product_id.id,
                ))

        res = super().unlink()

        for transfer_id, product_id in lines_to_delete:
            transfer_line = TransferLine.search([
                ('transfer_id', '=', transfer_id),
                ('product_id', '=', product_id),
            ], limit=1)
            if transfer_line:
                transfer_line.unlink()

        return res

    @api.depends('quantity')
    def _compute_bultos(self):
        for record in self:
            if record.product_id and record.quantity > 0:
                if record.uxb:
                    record.bultos = record.quantity / record.uxb_client
                else:
                    record.uxb = record.product_id.packaging_ids[0].qty or 1                    
                    record.bultos = record.quantity / record.uxb_client


    @api.onchange('product_id')
    def _onchange_uxb(self):
        for record in self:
            if record.product_id:
                record.uxb = record.product_id.packaging_ids[0].qty or 1