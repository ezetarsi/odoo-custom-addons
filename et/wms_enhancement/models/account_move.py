from odoo import models, fields, api, _


class AccountMoveInherit(models.Model):
    _inherit = 'account.move'

    transfer_id = fields.Many2one(string="Transferencia", comodel_name="wms.transfer")
    task_id = fields.Many2one(string="Tarea", comodel_name="wms.task", index=True)
    sale_ids = fields.Many2many(string="Pedidos de Venta", comodel_name="sale.order")
    is_merge = fields.Boolean(string="¿Es una factura de merge?", default=False)

    def action_open_wms_task(self):
       self.ensure_one()
       if not self.task_id:
           return False

       return {
           'type': 'ir.actions.act_window',
           'name': _('Tarea WMS'),
           'res_model': 'wms.task',
           'view_mode': 'form',
           'res_id': self.task_id.id,
           'target': 'current',
        }
       
    def action_post(self):
        res = super().action_post()
        for move in self:
            if move.move_type == 'out_invoice' and move.transfer_id:
                transfer_lines = move._get_invoice_transfer_lines()
                if transfer_lines:
                    transfer_lines.update_qty_pending_done_invoiced_batch()
                    transfer_lines.update_availability()
        return res

    def unlink(self):
        tasks = self.mapped('task_id')
        res = super().unlink()
        for task in tasks:
            remaining_moves_count = self.env['account.move'].search_count([
                ('task_id', '=', task.id),
            ])
            if not remaining_moves_count:
                task.invoice_state = 'no'
        return res
    
    def _get_invoice_transfer_lines(self):
        self.ensure_one()
        if not self.transfer_id:
            return self.env['wms.transfer.line']

        invoice_lines = self.invoice_line_ids.filtered(lambda l: not l.display_type)
        sale_lines = invoice_lines.mapped('sale_line_ids')
        transfer_lines = self.env['wms.transfer.line']

        if sale_lines:
            transfer_lines |= self.env['wms.transfer.line'].search([
                ('transfer_id', '=', self.transfer_id.id),
                ('sale_line_id', 'in', sale_lines.ids),
            ])
        return transfer_lines