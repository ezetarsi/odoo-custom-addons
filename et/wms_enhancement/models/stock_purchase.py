from odoo import models, fields, api, _
from odoo.exceptions import UserError, ValidationError


class StockPurchase(models.Model):
    _name = 'stock.purchase'
    _description = 'Stock de Insumos'
    _inherit = ['mail.thread']
    _rec_name = 'product_id'
    _order = 'default_code, id'

    product_id = fields.Many2one(
        'product.product', string="Insumo",
        required=True, index=True, ondelete='restrict', tracking=True,
    )
    default_code = fields.Char(related='product_id.default_code', string="Código", store=True)
    # Cantidades
    fisico_unidades = fields.Float(string="Físico", default=0.0, tracking=True)
    comprometido_unidades = fields.Float(string="Comprometido", default=0.0, tracking=True)
    disponible_unidades = fields.Float(string="Disponible", compute='_compute_disponible', store=True)
    # Bultos
    uxb = fields.Integer(string="UxB", default=1)
    bultos = fields.Float(string="Bultos", compute='_compute_bultos', store=True)
    # Reposición
    minimo_unidades = fields.Float(string="Stock Mínimo", default=0.0)
    needs_restock = fields.Boolean(string="Reponer", compute='_compute_needs_restock', store=True)
    location = fields.Char(string="Ubicación Física")
    date_last_move = fields.Datetime(string="Último Movimiento", readonly=True)
    active = fields.Boolean(default=True)
    move_ids = fields.One2many('stock.purchase.move', 'stock_purchase_id', string="Movimientos")
    move_count = fields.Integer(compute='_compute_move_count')

    _sql_constraints = [
        ('product_uniq',
         'unique(product_id)',
         'Ya existe un registro de stock de insumos para este producto.'),
    ]

    # ---------------- COMPUTES ----------------
    @api.depends('fisico_unidades', 'comprometido_unidades')
    def _compute_disponible(self):
        for rec in self:
            rec.disponible_unidades = (rec.fisico_unidades or 0.0) - (rec.comprometido_unidades or 0.0)

    @api.depends('fisico_unidades', 'uxb')
    def _compute_bultos(self):
        for rec in self:
            rec.bultos = (rec.fisico_unidades / rec.uxb) if rec.uxb else 0.0

    @api.depends('disponible_unidades', 'minimo_unidades')
    def _compute_needs_restock(self):
        for rec in self:
            rec.needs_restock = bool(
                rec.minimo_unidades > 0 and rec.disponible_unidades <= rec.minimo_unidades
            )

    def _compute_move_count(self):
        data = self.env['stock.purchase.move'].read_group(
            domain=[('stock_purchase_id', 'in', self.ids)],
            fields=['stock_purchase_id'],
            groupby=['stock_purchase_id'],
            lazy=False,
        )
        counts = {row['stock_purchase_id'][0]: row['__count'] for row in data}
        for rec in self:
            rec.move_count = counts.get(rec.id, 0)

    @api.constrains('fisico_unidades', 'comprometido_unidades')
    def _check_no_negative(self):
        for rec in self:
            if rec.fisico_unidades < 0:
                raise ValidationError(_(
                    "El stock físico de %s no puede quedar negativo."
                ) % rec.product_id.display_name)
            if rec.comprometido_unidades < 0:
                raise ValidationError(_(
                    "El comprometido de %s no puede quedar negativo."
                ) % rec.product_id.display_name)

    # ---------------- HELPERS ----------------
    @api.model
    def _get_or_create(self, product):
        """Devuelve el registro de stock del insumo, creándolo si no existe."""
        rec = self.with_context(active_test=False).search([('product_id', '=', product.id)], limit=1)
        if rec:
            if not rec.active:
                rec.active = True
            return rec
        return self.create({
            'product_id': product.id,
            'uxb': 1,
        })

    def apply_move(self, quantity, move_type, reason=False, origin=False,
                   task_id=False, purchase_id=False, partner_id=False):
        """
        Único punto de entrada para mover stock de insumos.
        quantity siempre positiva; el signo lo define move_type.
        """
        self.ensure_one()
        quantity = abs(quantity or 0.0)
        if not quantity:
            return self.env['stock.purchase.move']

        signo = 1 if move_type in ('income', 'adjustment_in') else -1
        qty_before = self.fisico_unidades
        qty_after = qty_before + (signo * quantity)

        if qty_after < 0:
            raise UserError(_(
                "No hay stock suficiente de %(prod)s.\nDisponible: %(disp)s / Solicitado: %(qty)s"
            ) % {
                'prod': self.product_id.display_name,
                'disp': qty_before,
                'qty': quantity,
            })

        self.write({
            'fisico_unidades': qty_after,
            'date_last_move': fields.Datetime.now(),
        })

        return self.env['stock.purchase.move'].create({
            'stock_purchase_id': self.id,
            'product_id': self.product_id.id,
            'quantity': quantity,
            'type': move_type,
            'reason': reason,
            'origin': origin,
            'task_id': task_id,
            'purchase_id': purchase_id,
            'partner_id': partner_id,
            'qty_before': qty_before,
            'qty_after': qty_after,
            'date': fields.Datetime.now(),
            'user_id': self.env.user.id,
        })

    def action_open_moves(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Movimientos de %s') % self.product_id.display_name,
            'res_model': 'stock.purchase.move',
            'view_mode': 'tree,form',
            'domain': [('stock_purchase_id', '=', self.id)],
            'context': {'default_stock_purchase_id': self.id},
        }


class StockPurchaseMove(models.Model):
    _name = 'stock.purchase.move'
    _description = 'Movimiento de Stock de Insumos'
    _order = 'date desc, id desc'

    stock_purchase_id = fields.Many2one(
        'stock.purchase', string="Stock Insumo",
        required=True, index=True, ondelete='cascade',
    )
    product_id = fields.Many2one('product.product', string="Insumo", required=True, index=True)
    quantity = fields.Float(string="Cantidad", required=True)
    qty_before = fields.Float(string="Stock Anterior", readonly=True)
    qty_after = fields.Float(string="Stock Posterior", readonly=True)
    type = fields.Selection(string="Tipo", selection=[
        ('income', 'Ingreso'),
        ('consumption', 'Consumo'),
        ('adjustment_in', 'Ajuste (+)'),
        ('adjustment_out', 'Ajuste (-)'),
    ], required=True)
    reason = fields.Selection(string="Motivo", selection=[
        ('purchase', 'Compra'),
        ('internal_use', 'Uso Interno'),
        ('damage', 'Rotura / Merma'),
        ('inventory', 'Ajuste de Inventario'),
        ('other', 'Otro'),
    ])
    origin = fields.Char(string="Documento")
    task_id = fields.Many2one('wms.task', string="Tarea WMS", index=True)
    purchase_id = fields.Many2one('purchase.order', string="Pedido de Compra", index=True)
    partner_id = fields.Many2one('res.partner', string="Proveedor")
    date = fields.Datetime(string="Fecha", required=True, default=fields.Datetime.now, index=True)
    user_id = fields.Many2one('res.users', string="Usuario", default=lambda self: self.env.user)
    note = fields.Text(string="Observaciones")