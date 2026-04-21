from odoo import models, fields, _

class WMSTaskCancelWizard(models.TransientModel):
    _name = 'wms.task.cancel.wizard'
    _description = 'Wizard confirmar cancelación de tarea'

    wms_task_id = fields.Many2one('wms.task', string='Tarea', required=True)

    def action_confirm_cancel(self):
        self.ensure_one()
        self.wms_task_id.action_cancel_task()
        return {'type': 'ir.actions.act_window_close'}