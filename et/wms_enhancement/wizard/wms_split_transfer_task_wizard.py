# -*- coding: utf-8 -*-
from odoo import models, fields, api, _
from odoo.exceptions import UserError


class WmsSplitTransferTaskWizard(models.TransientModel):
    _name = "wms.split.transfer.task.wizard"
    _description = "Wizard para dividir tareas de transferencia"

    wms_transfer_id = fields.Many2one(
        "wms.transfer",
        string="Tarea de Transferencia a dividir",
        required=True
    )

    selected_transfer_line_ids = fields.Many2many(
        "wms.transfer.line",
        string="Líneas a dividir",
    )

    wms_slip_line_ids = fields.One2many(
        "wms.split.transfer.task.line.wizard",
        "wizard_id",
        string="Líneas de la tarea"
    )

    @api.onchange('wms_transfer_id')
    def _onchange_wms_transfer_id(self):
        self.selected_transfer_line_id = False
        self.wms_slip_line_ids = [(5, 0, 0)]

    @api.onchange('selected_transfer_line_id')
    def _onchange_selected_transfer_line_id(self):
        for wizard in self:
            if not wizard.selected_transfer_line_id:
                continue

            # no repetir la misma línea
            exists = wizard.wms_slip_line_ids.filtered(
                lambda l: l.wms_transfer_line_id.id == wizard.selected_transfer_line_id.id
            )
            if not exists:
                wizard.wms_slip_line_ids = [(0, 0, {
                    'wms_transfer_line_id': wizard.selected_transfer_line_id.id,
                    'qty_slip': 0,
                })]

            # limpiar selector para permitir agregar otra
            wizard.selected_transfer_line_id = False

    def action_slip_dividir(self):
        self.ensure_one()

        if not self.wms_transfer_id:
            raise UserError(_("Debe seleccionar una tarea de transferencia para dividir."))

        valid_lines = self.wms_slip_line_ids.filtered(lambda l: l.wms_transfer_line_id)

        if not valid_lines:
            raise UserError(_("Debe seleccionar al menos una línea para dividir."))

        if any(line.qty_slip <= 0 for line in valid_lines):
            raise UserError(_("Todas las líneas seleccionadas deben tener una cantidad mayor a cero para dividir la tarea."))

        vals = {
            'transfer_id': self.wms_transfer_id.id,
            'type': 'preparation',
            'invoicing_type': self.wms_transfer_id.sale_type,
            'state_preparation': 'pending',
            'digip_state': 'no',
            'partner_id': self.wms_transfer_id.partner_id.id,
            'partner_address_id': self.wms_transfer_id.partner_address_id.id,
            'company_id': self.wms_transfer_id.company_id.id,
        }
        task_id = self.env['wms.task'].create(vals)

        for line in valid_lines:
            self.env['wms.task.line'].create({
                'task_id': task_id.id,
                'transfer_line_id': line.wms_transfer_line_id.id,
                'sale_line_id': line.wms_transfer_line_id.sale_line_id.id,
                'product_id': line.wms_transfer_line_id.product_id.id,
                'quantity': line.qty_slip,
            })

        task_id.calculate_bultos_demand()

        return {
            'name': _('Tarea de Transferencia Dividida'),
            'type': 'ir.actions.act_window',
            'res_model': 'wms.task',
            'view_mode': 'form',
            'res_id': task_id.id,
        }


class WmsSplitTransferTaskLineWizard(models.TransientModel):
    _name = "wms.split.transfer.task.line.wizard"
    _description = "Líneas del wizard para dividir tareas de transferencia"

    wizard_id = fields.Many2one(
        "wms.split.transfer.task.wizard",
        string="Wizard",
        ondelete="cascade"
    )

    wms_transfer_line_id = fields.Many2one(
        "wms.transfer.line",
        string="Línea de tarea original",
    )

    product_id = fields.Many2one(
        "product.product",
        string="Producto",
        related="wms_transfer_line_id.product_id",
        store=True
    )

    qty_demand = fields.Integer(
        string="Demanda Inicial",
        related="wms_transfer_line_id.qty_demand",
        store=True
    )

    uxb = fields.Integer(
        string="UxB Original",
        related="wms_transfer_line_id.uxb",
        store=True
    )

    bultos = fields.Float(
        string="Bultos",
        related="wms_transfer_line_id.bultos",
        store=True
    )

    qty_slip = fields.Integer(
        string="Demanda a dividir",
        required=True
    )