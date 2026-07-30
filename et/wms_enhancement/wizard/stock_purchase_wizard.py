from odoo import models, fields, api, _
from odoo.exceptions import UserError


class StockPurchaseLoadWizard(models.TransientModel):
    _name = 'stock.purchase.load.wizard'
    _description = 'Cargar Stock de Insumo'

    product_id = fields.Many2one(
        'product.product', string="Insumo",
        domain=[('purchase_ok', '=', True)], required=True,
    )
    quantity = fields.Float(string="Cantidad a Cargar", required=True)
    uxb = fields.Integer(string="UxB", default=1)
    minimo_unidades = fields.Float(string="Stock Mínimo", default=0.0)
    location = fields.Char(string="Ubicación Física")
    reason = fields.Selection(string="Motivo", selection=[
        ('purchase', 'Compra'),
        ('inventory', 'Ajuste de Inventario'),
        ('other', 'Otro'),
    ], default='inventory', required=True)
    origin = fields.Char(string="Documento")
    note = fields.Text(string="Observaciones")

    existing_stock_id = fields.Many2one(
        'stock.purchase', string="Registro Existente",
        compute='_compute_existing_stock',
    )
    existing_qty = fields.Float(string="Stock Actual", related='existing_stock_id.fisico_unidades')

    @api.depends('product_id')
    def _compute_existing_stock(self):
        for wizard in self:
            wizard.existing_stock_id = self.env['stock.purchase'].with_context(
                active_test=False
            ).search([('product_id', '=', wizard.product_id.id)], limit=1)

    def action_confirm(self):
        self.ensure_one()
        if self.quantity <= 0:
            raise UserError(_("La cantidad a cargar debe ser mayor a cero."))

        stock = self.env['stock.purchase']._get_or_create(self.product_id)

        vals = {}
        if self.uxb:
            vals['uxb'] = self.uxb
        if self.minimo_unidades:
            vals['minimo_unidades'] = self.minimo_unidades
        if self.location:
            vals['location'] = self.location
        if vals:
            stock.write(vals)

        move = stock.apply_move(
            quantity=self.quantity,
            move_type='income',
            reason=self.reason,
            origin=self.origin,
        )
        if self.note:
            move.note = self.note

        return {
            'type': 'ir.actions.act_window',
            'name': _('Stock de Insumos'),
            'res_model': 'stock.purchase',
            'view_mode': 'form',
            'res_id': stock.id,
            'target': 'current',
        }


class StockPurchaseAdjustWizard(models.TransientModel):
    _name = 'stock.purchase.adjust.wizard'
    _description = 'Ajustar Stock de Insumo'

    stock_purchase_id = fields.Many2one(
        'stock.purchase', string="Insumo", required=True, ondelete='cascade',
    )
    product_id = fields.Many2one(
        'product.product', string="Producto",
        related='stock_purchase_id.product_id', readonly=True,
    )
    fisico_unidades = fields.Float(
        string="Stock Actual", related='stock_purchase_id.fisico_unidades', readonly=True,
    )
    move_type = fields.Selection(string="Tipo", selection=[
        ('consumption', 'Consumo'),
        ('adjustment_out', 'Ajuste (-)'),
        ('adjustment_in', 'Ajuste (+)'),
    ], default='consumption', required=True)
    quantity = fields.Float(string="Cantidad", required=True)
    reason = fields.Selection(string="Motivo", selection=[
        ('internal_use', 'Uso Interno'),
        ('damage', 'Rotura / Merma'),
        ('inventory', 'Ajuste de Inventario'),
        ('other', 'Otro'),
    ], default='internal_use', required=True)
    origin = fields.Char(string="Documento")
    note = fields.Text(string="Observaciones")
    qty_result = fields.Float(string="Stock Resultante", compute='_compute_qty_result')

    @api.depends('stock_purchase_id', 'move_type', 'quantity')
    def _compute_qty_result(self):
        for wizard in self:
            signo = 1 if wizard.move_type == 'adjustment_in' else -1
            wizard.qty_result = (
                wizard.stock_purchase_id.fisico_unidades + (signo * abs(wizard.quantity or 0.0))
            )

    def action_confirm(self):
        self.ensure_one()
        if self.quantity <= 0:
            raise UserError(_("La cantidad a ajustar debe ser mayor a cero."))

        move = self.stock_purchase_id.apply_move(
            quantity=self.quantity,
            move_type=self.move_type,
            reason=self.reason,
            origin=self.origin,
        )
        if self.note:
            move.note = self.note

        return {'type': 'ir.actions.act_window_close'}
