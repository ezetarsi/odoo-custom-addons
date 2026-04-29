from odoo import api, fields, models, _
from odoo.exceptions import UserError
import base64
import re
import unicodedata
from io import BytesIO
from datetime import datetime, date
from openpyxl import load_workbook
import logging

_logger = logging.getLogger(__name__)

class WmsMergeTransfersTask(models.TransientModel):
    _name = "wms.merge.transfers.task.wizard"
    _description = "Wizard para fusionar transferencias en una tarea"

    wms_transfer_ids = fields.Many2many(
        "wms.transfer",
        string="Transferencias - Merge Task",
    )

    def action_generate_merge_transfers_task(self):
        vals = {}
        for transfer in self.wms_transfer_ids:
            #mismo partner_id
            if vals.get('partner_id') and vals['partner_id'] != transfer.partner_id.id:
                raise UserError(_("Las transferencias seleccionadas deben tener el mismo cliente"))
            #validar que tienen el mismo partner_address_id
            if vals.get('partner_address_id') and vals['partner_address_id'] != transfer.partner_address_id.id:
                raise UserError(_("Las transferencias seleccionadas deben tener el mismo destino"))
            #validar que tienen el mismo company_id
            if vals.get('company_id') and vals['company_id'] != transfer.company_id.id:
                raise UserError(_("Las transferencias seleccionadas deben pertenecer a la misma compañía"))
            #sean el mismo sale_type
            if vals.get('sale_type') and vals['sale_type'] != transfer.sale_type:
                raise UserError(_("Las transferencias seleccionadas deben tener el mismo tipo de Facturación"))
            vals['partner_id'] = transfer.partner_id.id
            vals['partner_address_id'] = transfer.partner_address_id.id
            vals['company_id'] = transfer.company_id.id
            vals['sale_type'] = transfer.sale_type
            vals['transfer_ids'] = self.wms_transfer_ids.ids
            vals['type'] = 'preparation'
            vals['invoicing_type'] = transfer.sale_type
            vals['state_preparation'] = 'pending'
            vals['digip_state'] = 'no'
            for line in transfer.line_ids:
                if line.qty_pending > 0:
                    vals.setdefault('task_line_ids', [])
                    vals['task_line_ids'].append((0, 0, {
                        'transfer_line_id': line.id,
                        'sale_line_id': line.sale_line_id.id,
                        'product_id': line.product_id.id,
                        'quantity': line.qty_pending,
                        'lot': line.lot_name,
                    }))
        task = self.env['wms.task'].create(vals)
        return {
            'type': 'ir.actions.act_window',
            'name': _('Tarea WMS - Merge Transferencias'),
            'res_model': 'wms.task',
            'view_mode': 'form',
            'res_id': task.id,
            'target': 'current',
        }