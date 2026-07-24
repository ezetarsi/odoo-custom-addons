from odoo import models, fields, api, _


class AccountMoveInherit(models.Model):
    _inherit = 'account.move'

    transfer_id = fields.Many2one(string="Transferencia",comodel_name="wms.transfer",copy=False,)

    # Tarea principal, útil para compatibilidad con lo viejo
    task_id = fields.Many2one(string="Tarea", comodel_name="wms.task", index=True, copy=False)
    task_ids = fields.Many2many(
        string="Tareas",
        comodel_name="wms.task",
        relation="account_move_wms_task_rel",
        column1="move_id",
        column2="task_id",
        copy=False,
    )
    task_count = fields.Integer(string="Tareas", compute="_compute_task_count")
    sale_ids = fields.Many2many(string="Pedidos de Venta", comodel_name="sale.order", copy=False)
    is_merge = fields.Boolean(string="¿Es una factura de merge?", default=False, copy=False)
    
    
    def _compute_task_count(self):
        for move in self:
            tasks = move.task_ids
            if not tasks and move.task_id:
                tasks = move.task_id

            move.task_count = len(tasks)

    def action_open_wms_task(self):
        self.ensure_one()

        tasks = self.task_ids
        if not tasks and self.task_id:
            tasks = self.task_id

        if not tasks:
            return False

        if len(tasks) == 1:
            return {
                'type': 'ir.actions.act_window',
                'name': _('Tarea WMS'),
                'res_model': 'wms.task',
                'view_mode': 'form',
                'views': [(False, 'form')],
                'res_id': tasks.id,
                'target': 'current',
            }

        return {
            'type': 'ir.actions.act_window',
            'name': _('Tareas WMS'),
            'res_model': 'wms.task',
            'view_mode': 'tree,form',
            'views': [(False, 'tree'), (False, 'form')],
            'domain': [('id', 'in', tasks.ids)],
            'target': 'current',
        }

    def action_post(self):
        res = super().action_post()

        for move in self:
            if move.move_type != 'out_invoice':
                continue

            transfer_lines = move._get_invoice_transfer_lines()
            if transfer_lines:
                transfer_lines.update_qty_pending_done_invoiced_batch()

            tasks = move.task_ids
            if not tasks and move.task_id:
                tasks = move.task_id

            if tasks:
                tasks.write({'invoice_state': 'invoiced'})
                tasks._sync_sale_lines_wms_qtys()

        return res

    def unlink(self):
        tasks = self.mapped('task_ids') | self.mapped('task_id')
        res = super().unlink()
        if tasks:
            for task in tasks:
                remaining_moves_count = self.env['account.move'].search_count([
                    ('move_type', '=', 'out_invoice'),
                    '|',
                    ('task_id', '=', task.id),
                    ('task_ids', 'in', task.id),
                ])

                if not remaining_moves_count:
                    task.invoice_state = 'no'
                    if task.type != 'reception':                    
                        task._sync_sale_lines_wms_qtys()
                    else:
                        task.is_invoice_advanced = False
        return res

    def _get_invoice_transfer_lines(self):
        self.ensure_one()

        transfer_lines = self.env['wms.transfer.line']
        tasks = self.task_ids
        if not tasks and self.task_id:
            tasks = self.task_id

        # Caso nuevo:
        if tasks:
            transfer_lines |= tasks.mapped('task_line_ids.transfer_line_id')
            return transfer_lines.filtered(lambda l: l)

        # Caso viejo:
        if not self.transfer_id:
            return transfer_lines

        invoice_lines = self.invoice_line_ids.filtered(lambda l: not l.display_type)
        sale_lines = invoice_lines.mapped('sale_line_ids')
        if sale_lines:
            transfer_lines |= self.env['wms.transfer.line'].search([
                ('transfer_id', '=', self.transfer_id.id),
                ('sale_line_id', 'in', sale_lines.ids),
            ])
        return transfer_lines