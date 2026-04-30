from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
import base64
import re
import unicodedata
from io import BytesIO
from datetime import datetime, date
from openpyxl import load_workbook
from odoo.tools.float_utils import float_compare
import logging

_logger = logging.getLogger(__name__)

class WmsMergeTransfersTask(models.TransientModel):
    _name = "wms.merge.transfers.task.wizard"
    _description = "Wizard para fusionar transferencias en una tarea"

    wms_transfer_ids = fields.Many2many(
        "wms.transfer",
        string="Merge Transferencias - Tarea",
    )

    def action_generate_merge_transfers_task(self):
        self.ensure_one()

        vals = {}
        product_seen = {}

        if len(self.wms_transfer_ids) < 2:
            raise ValidationError(_("Debe seleccionar al menos 2 transferencias para fusionar."))

        # =========================
        # VALIDACIONES DE CABECERA
        # =========================
        for transfer in self.wms_transfer_ids:

            if vals.get('partner_id') and vals['partner_id'] != transfer.partner_id.id:
                raise ValidationError(_("Las transferencias seleccionadas deben tener el mismo cliente."))

            if vals.get('partner_address_id') and vals['partner_address_id'] != transfer.partner_address_id.id:
                raise ValidationError(_("Las transferencias seleccionadas deben tener el mismo destino."))

            if vals.get('company_id') and vals['company_id'] != transfer.company_id.id:
                raise ValidationError(_("Las transferencias seleccionadas deben pertenecer a la misma compañía."))

            if vals.get('sale_type') and vals['sale_type'] != transfer.sale_type:
                raise ValidationError(_("Las transferencias seleccionadas deben tener el mismo tipo de Facturación."))

            wms_task_merge_exist = self.env['wms.task'].search([
                ('is_merge', '=', True),
                ('transfer_ids', 'in', self.wms_transfer_ids.ids),
            ], limit=1)

            if wms_task_merge_exist:
                raise ValidationError(_("Ya existe una tarea generada con merge, para las transferencias seleccionadas."))

            vals['partner_id'] = transfer.partner_id.id
            vals['partner_address_id'] = transfer.partner_address_id.id
            vals['company_id'] = transfer.company_id.id
            vals['invoicing_type'] = transfer.sale_type
            vals['type'] = 'preparation'
            vals['invoicing_type'] = transfer.sale_type
            vals['state_preparation'] = 'pending'
            vals['digip_state'] = 'no'
            vals['is_merge'] = True

        # Si transfer_ids es Many2many, usar comando (6, 0, ids)
        vals['transfer_ids'] = [(6, 0, self.wms_transfer_ids.ids)]

        # =========================
        # VALIDAR PRODUCTOS DUPLICADOS
        # =========================
        for transfer in self.wms_transfer_ids:
            lines = transfer.line_ids.filtered(lambda l:
                float_compare(l.available_percent or 0.0, 100.0, precision_digits=6) == 0
                and (l.qty_pending or 0) > 0
            )
            for line in lines:
                product = line.product_id

                if not product:
                    continue

                if product.id in product_seen:
                    first_transfer = product_seen[product.id]

                    raise ValidationError(_(
                        "No se pueden fusionar transferencias que tengan el mismo producto.\n\n"
                        "Producto duplicado:\n[%s] %s\n\n"
                        "Aparece en:\n- %s\n- %s"
                    ) % (
                        product.default_code or '',
                        product.display_name,
                        first_transfer.display_name,
                        transfer.display_name,
                    ))

                product_seen[product.id] = transfer

        task = self.env['wms.task'].create(vals)

        # =========================
        # CREAR LÍNEAS DE TAREA
        # =========================
        product_list = []

        for transfer in self.wms_transfer_ids:
            for line in transfer.available_line_ids:
                product_info = {
                    'task_id': task.id,
                    'transfer_line_id': line.id,
                    'sale_line_id': line.sale_line_id.id,
                    'product_id': line.product_id.id,
                    'quantity': line.qty_demand,
                    'lot': line.lot_name,
                }
                product_list.append(product_info)

        if product_list:
            self.env['wms.task.line'].create(product_list)

        return {
            'type': 'ir.actions.act_window',
            'name': _('Tarea WMS - Merge Transferencias'),
            'res_model': 'wms.task',
            'view_mode': 'form',
            'res_id': task.id,
            'target': 'current',
        }