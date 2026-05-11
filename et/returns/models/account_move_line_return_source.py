# -*- coding: utf-8 -*-
from odoo import models, fields, api, _
from odoo.exceptions import UserError
from odoo.tools.float_utils import float_compare
from collections import defaultdict
import logging
_logger = logging.getLogger(__name__)


class AccountMoveLineReturnSource(models.Model):
    _name = "account.move.line.return.source"
    _description = "Origen de devolución por línea de nota de crédito"

    credit_note_line_id = fields.Many2one(
        "account.move.line",
        string="Línea de Nota de Crédito",
        required=True,
        ondelete="cascade",
        index=True,
    )

    source_invoice_line_id = fields.Many2one(
        "account.move.line",
        string="Línea de Factura Origen",
        required=True,
        ondelete="restrict",
        index=True,
    )

    quantity = fields.Float(
        string="Cantidad Devuelta",
        digits="Product Unit of Measure",
        required=True,
    )