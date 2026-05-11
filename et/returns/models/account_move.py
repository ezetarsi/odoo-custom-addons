# -*- coding: utf-8 -*-
from odoo import models, fields, api, _
from odoo.exceptions import UserError
from odoo.tools.float_utils import float_compare
from collections import defaultdict
import logging

_logger = logging.getLogger(__name__)


class AccountMoveInherit(models.Model):
    _inherit = "account.move"

    return_move = fields.Many2one(
        comodel_name="return.move",
        string="Devolución",
        copy=False,
        index=True,
    )

    def depends_data_returns(self):
        return False
    # def action_post(self):
    #     refund_moves = self.filtered(lambda m: m.move_type == 'out_refund')

    #     source_lines = refund_moves.mapped('invoice_line_ids.return_source_invoice_line_id')

    #     if source_lines:
    #         self.env.cr.execute(
    #             "SELECT id FROM account_move_line WHERE id IN %s FOR UPDATE",
    #             [tuple(source_lines.ids)]
    #         )

    #         qty_by_source_line = defaultdict(float)

    #         for move in refund_moves:
    #             for line in move.invoice_line_ids:
    #                 source_line = line.return_source_invoice_line_id

    #                 if not source_line:
    #                     continue

    #                 qty_by_source_line[source_line] += line.quantity

    #         for source_line, qty_to_add in qty_by_source_line.items():
    #             product = source_line.product_id
    #             rounding = product.uom_id.rounding or 0.01

    #             available_qty = source_line.quantity - source_line.qty_devolucion

    #             if float_compare(qty_to_add, available_qty, precision_rounding=rounding) > 0:
    #                 raise UserError(_(
    #                     "No se puede confirmar la nota de crédito.\n\n"
    #                     "Producto: %(product)s\n"
    #                     "Factura origen: %(invoice)s\n"
    #                     "Cantidad facturada: %(quantity)s\n"
    #                     "Cantidad ya devuelta: %(returned)s\n"
    #                     "Cantidad disponible: %(available)s\n"
    #                     "Cantidad que intenta devolver: %(to_return)s"
    #                 ) % {
    #                     'product': product.display_name,
    #                     'invoice': source_line.move_id.display_name,
    #                     'quantity': source_line.quantity,
    #                     'returned': source_line.qty_devolucion,
    #                     'available': available_qty,
    #                     'to_return': qty_to_add,
    #                 })

    #     res = super().action_post()

    #     for source_line, qty_to_add in qty_by_source_line.items():
    #         source_line.qty_devolucion += qty_to_add
    #     return res


class AccountMoveLineInherit(models.Model):
    _inherit = "account.move.line"
    _description = "Extensión de account.move.line"


    qty_devolucion = fields.Float(string='Cantidad Devolución', 
        digits='Product Unit of Measure', 
        default=0.0, 
        copy=False,
        help="Cantidad de producto que se ha devuelto. No puede ser negativa ni exceder la cantidad facturada.")
    
    return_source_invoice_line_id = fields.Many2one(
        'account.move.line',
        string='Línea de Factura Origen Devolución',
        copy=False,
        index=True,
        ondelete='restrict',
    )

    _sql_constraints = [
        (
            'qty_devolucion_positive', 
            'CHECK(qty_devolucion >= 0)', 
            'La cantidad de devolución no puede ser negativa.'
        ),
        (   
            'qty_devolucion_not_exceed_quantity', 
            'CHECK(qty_devolucion <= quantity)', 
            'La cantidad de devolución no puede ser mayor a la cantidad facturada.'
        ),
    ]
    

