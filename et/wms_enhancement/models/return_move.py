from odoo import _, models, fields, api
from time import perf_counter
from odoo.exceptions import ValidationError
from odoo.tools.float_utils import float_compare
import logging
_logger = logging.getLogger(__name__)

class ReturnMove(models.Model):
    _inherit = 'return.move'


    def action_create_credit_notes(self):
        res = super(ReturnMove, self).action_create_credit_notes()
        for return_move in self:
            return_move.action_update_stock_erp()
        return res

    def action_update_stock_erp(self):
        for return_move in self:
            for line in return_move.move_lines:
                if line.quantity_healthy == 0:
                    continue
                stock_erp = self.env['stock.erp'].search([('product_id', '=', line.product_id.id)], limit=1)
                if stock_erp:
                    stock_erp.write({
                        'fisico_unidades': stock_erp.fisico_unidades + line.quantity_healthy
                    })