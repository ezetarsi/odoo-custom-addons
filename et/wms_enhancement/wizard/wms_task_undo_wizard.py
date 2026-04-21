from odoo import models, fields, _

class WMSTaskUndoWizard(models.TransientModel):
    _name = 'wms.task.undo.wizard'
    _description = 'Wizard confirmar deshacer tarea'

    wms_task_id = fields.Many2one('wms.task', string='Tarea', required=True)

    def action_confirm_undo(self):
        self.ensure_one()
        self.wms_task_id.action_undo_task()
        return {'type': 'ir.actions.act_window_close'}