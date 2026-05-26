from odoo import models, fields, _

class WMSTaskUndoWizard(models.TransientModel):
    _name = 'wms.task.undo.wizard'
    _description = 'Wizard confirmar deshacer tarea'

    wms_task_id = fields.Many2one('wms.task', string='Tarea', required=True)
    wms_task_ids = fields.Many2many('wms.task', string='Tareas')

    def action_confirm_undo(self):
        self.ensure_one()
        if self.wms_task_ids:
            for task in self.wms_task_ids:
                task.action_undo_task()
        elif self.wms_task_id:
            self.wms_task_id.action_undo_task()

        return {'type': 'ir.actions.act_window_close'}