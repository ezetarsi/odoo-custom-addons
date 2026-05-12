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
            if move.task_id and move.move_type == 'out_invoice':
                move.task_id.consume_stock()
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