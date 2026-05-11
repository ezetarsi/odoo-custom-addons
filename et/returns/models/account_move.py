# -*- coding: utf-8 -*-
from odoo import models, fields, api, _
from odoo.exceptions import UserError
from odoo.tools.float_utils import float_compare
from collections import defaultdict
import logging

_logger = logging.getLogger(__name__)


class AccountMoveInherit(models.Model):
    _inherit = "account.move"

    return_move = fields.Many2one(comodel_name="return.move", string="Devolución", copy=False, index=True)

    def action_post(self):
        # Solo NC de cliente creadas desde devolución
        refund_moves = self.filtered(
            lambda m: m.move_type == "out_refund" and m.return_move
        )

        # Si no hay NC de devolución, sigue el flujo normal de Odoo
        if not refund_moves:
            return super().action_post()

        qty_by_source_line_id = defaultdict(float)
        for move in refund_moves:
            for cn_line in move.invoice_line_ids:
                # Por seguridad, saltar líneas de sección/nota si existieran
                if cn_line.display_type:
                    continue

                if not cn_line.return_source_ids:
                    raise UserError(_(
                        "No se puede confirmar la nota de crédito porque una línea no tiene "
                        "orígenes de devolución cargados.\n\n"
                        "Producto: %s"
                    ) % (cn_line.product_id.display_name or cn_line.name))

                for source in cn_line.return_source_ids:
                    if not source.source_invoice_line_id:
                        continue

                    qty_by_source_line_id[source.source_invoice_line_id.id] += source.quantity

        source_line_ids = list(qty_by_source_line_id.keys())

        if source_line_ids:
            self.env.cr.execute(
                """
                SELECT id
                FROM account_move_line
                WHERE id IN %s
                FOR UPDATE
                """,
                [tuple(source_line_ids)]
            )

            source_lines = self.env["account.move.line"].browse(source_line_ids)

            for source_line in source_lines:
                qty_to_add = qty_by_source_line_id[source_line.id]
                product = source_line.product_id
                rounding = product.uom_id.rounding or 0.01

                available_qty = source_line.quantity - source_line.qty_devolucion

                if float_compare(qty_to_add, available_qty, precision_rounding=rounding) > 0:
                    raise UserError(_(
                        "No se puede confirmar la nota de crédito.\n\n"
                        "Producto: %(product)s\n"
                        "Factura origen: %(invoice)s\n"
                        "Cantidad facturada: %(quantity)s\n"
                        "Cantidad ya devuelta: %(returned)s\n"
                        "Cantidad disponible: %(available)s\n"
                        "Cantidad que intenta devolver: %(to_return)s"
                    ) % {
                        "product": product.display_name,
                        "invoice": source_line.move_id.display_name,
                        "quantity": source_line.quantity,
                        "returned": source_line.qty_devolucion,
                        "available": available_qty,
                        "to_return": qty_to_add,
                    })

        res = super().action_post()

        if source_line_ids:
            source_lines = self.env["account.move.line"].browse(source_line_ids)

            for source_line in source_lines:
                source_line.qty_devolucion += qty_by_source_line_id[source_line.id]
        return res

    def action_open_return_move(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": "Devolución",
            "res_model": "return.move",
            "view_mode": "form",
            "res_id": self.return_move.id,
            "target": "current",
        }
        
        

class AccountMoveLineInherit(models.Model):
    _inherit = "account.move.line"
    _description = "Extensión de account.move.line"

    qty_devolucion = fields.Float(
        string="Cantidad Devolución",
        digits="Product Unit of Measure",
        default=0.0,
        copy=False,
        help="Cantidad de producto que se ha devuelto. No puede ser negativa ni exceder la cantidad facturada.",
    )

    return_source_ids = fields.One2many(
        "account.move.line.return.source",
        "credit_note_line_id",
        string="Orígenes de Devolución",
        copy=False,
    )

    _sql_constraints = [
        (
            "qty_devolucion_positive",
            "CHECK(qty_devolucion >= 0)",
            "La cantidad de devolución no puede ser negativa.",
        ),
        (
            "qty_devolucion_not_exceed_quantity",
            "CHECK(qty_devolucion <= quantity)",
            "La cantidad de devolución no puede ser mayor a la cantidad facturada.",
        ),
    ]
    

