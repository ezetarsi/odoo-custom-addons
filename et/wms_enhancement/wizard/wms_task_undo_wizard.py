from odoo import models, fields, api

class WMSTaskUndoWizard(models.TransientModel):
    _name = 'wms.task.undo.wizard'
    _description = 'Wizard confirmar deshacer tarea'

    wms_task_id = fields.Many2one('wms.task', string='Tarea')
    wms_task_ids = fields.Many2many('wms.task', string='Tareas')

    show_single = fields.Boolean(string='Mostrar tarea')
    show_multiple = fields.Boolean(string='Mostrar tareas')

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        active_ids = self.env.context.get('active_ids', [])

        if len(active_ids) == 1:
            res.update({
                'wms_task_id': active_ids[0],
                'wms_task_ids': [(5, 0, 0)],
                'show_single': True,
                'show_multiple': False,
            })
        elif len(active_ids) > 1:
            res.update({
                'wms_task_id': False,
                'wms_task_ids': [(6, 0, active_ids)],
                'show_single': False,
                'show_multiple': True,
            })
        else:
            res.update({
                'show_single': False,
                'show_multiple': False,
            })

        return res

    def action_confirm_undo(self):
        self.ensure_one()

        if self.wms_task_ids:
            for task in self.wms_task_ids:
                task.action_undo_task()
        elif self.wms_task_id:
            self.wms_task_id.action_undo_task()

        return {'type': 'ir.actions.act_window_close'}