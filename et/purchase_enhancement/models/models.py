from odoo import models, fields, api
from odoo.exceptions import UserError


class PurchaseInherit(models.Model):
    _inherit = 'purchase.order'
    
    china_purchase = fields.Boolean('Compra china', default=False)

class PurchaseLineInherit(models.Model):
    _inherit = 'purchase.order.line'

    observaciones = fields.Text(string="Observaciones")
    
    @api.onchange('product_id')
    def _onchange_product_id(self):
        for record in self:
            if record.product_id:
                record.product_uom = 1
                
    @api.ondelete(at_uninstall=False)
    def _unlink_except_purchase_or_done(self):
        """
        Anula la restricción estándar que impide borrar líneas
        de compra en estado purchase/done.
        """
        return

    def unlink(self):
        moves = self.mapped('move_ids').exists()
        pickings = moves.mapped('picking_id').exists()
        # Cancelar movimientos no terminados
        moves_to_cancel = moves.filtered(lambda m: m.state not in ('cancel', 'done'))
        if moves_to_cancel:
            moves_to_cancel._action_cancel()

        # Borrar líneas detalladas del movimiento
        move_lines = moves.mapped('move_line_ids').exists()
        if move_lines:
            move_lines.unlink()

        # Borrar movimientos de stock
        moves_to_unlink = moves.filtered(lambda m: m.state != 'done').exists()
        if moves_to_unlink:
            moves_to_unlink.unlink()

        # Borrar la línea de compra
        res = super(PurchaseLineInherit, self).unlink()
        # Opcional: borrar recepciones vacías
        empty_pickings = pickings.filtered(
            lambda p: not p.move_lines and p.state not in ('done')
        )
        if empty_pickings:
            empty_pickings.action_cancel()
            empty_pickings.unlink()

        return res