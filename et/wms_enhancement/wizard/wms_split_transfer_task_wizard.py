# -*- coding: utf-8 -*-
from odoo import models, fields, api, _
# COLUMNA A CODIGO DE PRODUCTO EL DEFAULT_CODE Y EN LA COLUMNA B LA CANTIDAD A DIVIDIR
import base64
import io
import pandas as pd
from odoo.exceptions import UserError


class WmsSplitTransferTaskWizard(models.TransientModel):
    _name = "wms.split.transfer.task.wizard"
    _description = "Wizard para dividir tareas de transferencia"

    wms_transfer_id = fields.Many2one(
        "wms.transfer",
        string="Tarea de Transferencia a dividir",
        required=True
    )

    type = fields.Selection(
        [
            ('manual', 'Dividir de forma Manual'), 
            ('automatic', 'Dividir de forma Automática')
        ],
        string="Formas de Dividir",
        default='automatic',
        required=True
    )

    archive = fields.Binary(
        string="Archivo Excel",
        help="Archivo Excel con las cantidades a dividir por línea. Solo se utiliza si se selecciona la opción de dividir de forma automática."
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
        self.selected_transfer_line_ids = [(5, 0, 0)]
        self.wms_slip_line_ids = [(5, 0, 0)]

    @api.onchange('selected_transfer_line_ids')
    def _onchange_selected_transfer_line_ids(self):
        for wizard in self:
            selected_ids = wizard.selected_transfer_line_ids.ids

            # borrar líneas no seleccionadas
            new_lines = []
            existing_map = {
                line.wms_transfer_line_id.id: line
                for line in wizard.wms_slip_line_ids
                if line.wms_transfer_line_id
            }

            for transfer_line in wizard.selected_transfer_line_ids:
                if transfer_line.id in existing_map:
                    # mantener la línea existente para no perder qty_slip cargado
                    new_lines.append((1, existing_map[transfer_line.id].id, {}))
                else:
                    # crear nueva línea del wizard
                    new_lines.append((0, 0, {
                        'wms_transfer_line_id': transfer_line.id,
                        'qty_slip': transfer_line.qty_demand,  # por defecto se propone dividir toda la demanda
                    }))

            wizard.wms_slip_line_ids = [(5, 0, 0)] + new_lines

    def action_slip_dividir(self):
        self.ensure_one()

        if not self.wms_transfer_id:
            raise UserError(_("Debe seleccionar una tarea de transferencia para dividir."))
        
        if self.type == 'automatic' and not self.archive:
            raise UserError(_("Debe cargar un archivo Excel para dividir de forma automática."))

        if self.type == 'manual':
            if not self.wms_slip_line_ids:
                raise UserError(_("Debe seleccionar al menos una línea para dividir."))

            for line in self.wms_slip_line_ids:
                if not line.wms_transfer_line_id:
                    raise UserError(_("Debe seleccionar una línea válida."))

                if line.qty_slip <= 0:
                    raise UserError(_(
                        "Debe ingresar una cantidad mayor a cero para el producto %s."
                    ) % line.product_id.display_name)

                if line.qty_slip > line.qty_demand:
                    raise UserError(_(
                        "La cantidad a dividir no puede ser mayor que la demanda inicial para el producto %s."
                    ) % line.product_id.display_name)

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

            for line in self.wms_slip_line_ids:
                self.env['wms.task.line'].create({
                    'task_id': task_id.id,
                    'transfer_line_id': line.wms_transfer_line_id.id,
                    'sale_line_id': line.wms_transfer_line_id.sale_line_id.id,
                    'product_id': line.wms_transfer_line_id.product_id.id,
                    'quantity': line.qty_slip,
                })

            task_id.calculate_bultos_demand()
            #ejecutar la accion de wms.transfer
            self.wms_transfer_id.action_update_wms_transfer_lines()

            return {
                'name': _('Tarea de Transferencia Dividida'),
                'type': 'ir.actions.act_window',
                'res_model': 'wms.task',
                'view_mode': 'form',
                'res_id': task_id.id,
            }
        else:
            df = pd.read_excel(io.BytesIO(base64.b64decode(self.archive)), dtype={'Producto': str})
            df.columns = [str(col).strip() for col in df.columns]

            if 'Producto' not in df.columns or 'Cantidad' not in df.columns:
                raise UserError(_("El archivo Excel debe contener las columnas 'Producto' y 'Cantidad'."))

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

            line_vals = []

            for index, row in df.iterrows():
                default_code = str(row['Producto']).strip()
                qty_slip = int(float(row['Cantidad'] or 0))

                transfer_line = self.wms_transfer_id.line_ids.filtered(
                    lambda l: (l.product_id.default_code or '').strip() == default_code
                )

                if not transfer_line:
                    raise UserError(_("No se encontró la línea de transferencia para el producto con código %s.") % default_code)

                if len(transfer_line) > 1:
                    raise UserError(_("Hay más de una línea de transferencia para el producto con código %s.") % default_code)

                transfer_line = transfer_line[0]

                if qty_slip <= 0:
                    raise UserError(_("Debe ingresar una cantidad mayor a cero para el producto con código %s.") % default_code)

                if qty_slip > transfer_line.qty_demand:
                    raise UserError(_("La cantidad a dividir no puede ser mayor que la demanda inicial para el producto con código %s.") % default_code)

                line_vals.append({
                    'task_id': task_id.id,
                    'transfer_line_id': transfer_line.id,
                    'sale_line_id': transfer_line.sale_line_id.id,
                    'product_id': transfer_line.product_id.id,
                    'quantity': qty_slip,
                })

            self.env['wms.task.line'].create(line_vals)

            task_id.calculate_bultos_demand()
            self.wms_transfer_id.action_update_wms_transfer_lines()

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
        required=True,
        ondelete="cascade"
    )

    wms_transfer_line_id = fields.Many2one(
        "wms.transfer.line",
        string="Línea origen",
        required=True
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
    )