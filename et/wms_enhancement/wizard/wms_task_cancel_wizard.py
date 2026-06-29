from odoo import models, fields, _

class WMSTaskCancelWizard(models.TransientModel):
    _name = 'wms.task.cancel.wizard'
    _description = 'Wizard confirmar cancelación de tarea'

    wms_task_id = fields.Many2one('wms.task', string='Tarea', required=True)
    selection = fields.Selection([
        ('remitido', 'remitida'),
        ('no_send', 'No enviada'),
    ], string='Acción', required=True, default='no_send')

    def action_confirm_cancel(self):
        self.ensure_one()
        if self.selection == 'remitido':
            self.wms_task_id.action_cancel_task_remitido()
        else:
            self.wms_task_id.action_cancel_task_no_send()
        return {'type': 'ir.actions.act_window_close'}