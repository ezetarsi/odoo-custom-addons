# -*- coding: utf-8 -*-
from odoo import models, fields, api, _
from odoo.exceptions import UserError


class WmsSplitTransferTaskWizard(models.TransientModel):
    _name = "wms.split.transfer.task.wizard"
    _description = "Wizard para dividir tareas de transferencia"


    wms_transfer_id = fields.Many2one("wms.transfer", string="Tarea de Transferencia a dividir", required=True) 
    wms_slip_line_ids = fields.One2many("wms.split.transfer.task.line.wizard", "wizard_id", string="Líneas de la tarea")

    def action_slip_dividir(self):
        self.ensure_one()
        # Validar que se haya seleccionado una tarea
        if not self.wms_transfer_id:
            raise UserError(_("Debe seleccionar una tarea de transferencia para dividir."))
        if not self.wms_slip_line_ids:
            raise UserError(_("La tarea seleccionada no tiene líneas para dividir."))
        if any(line.qty_slip <= 0 for line in self.wms_slip_line_ids):
            raise UserError(_("Todas las líneas deben tener una cantidad mayor a cero para dividir la tarea."))
        #Crear la nueva tarea con las líneas seleccionadas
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
        
        #Crear las líneas de la nueva tarea basadas en las líneas del wizard
        for line in self.wms_slip_line_ids:
            self.env['wms.task.line'].create({
                'task_id': task_id.id,
                'transfer_line_id': line.wms_transfer_line_id.transfer_line_id.id,
                'sale_line_id': line.wms_transfer_line_id.sale_line_id.id,
                'product_id': line.wms_transfer_line_id.product_id.id,
                'quantity': line.qty_slip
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

    
    wizard_id = fields.Many2one("wms.split.transfer.task.wizard", string="Wizard", required=True, ondelete="cascade")
    wizard_transfer_id = fields.Many2one(
        "wms.transfer",
        string="Transferencia",
        related="wizard_id.wms_transfer_id",
        store=False,
        readonly=True,
    )
    wms_transfer_line_id = fields.Many2one("wms.transfer.line", domain="[('transfer_id', '=', wizard_id.wms_transfer_id)]", string="Línea de tarea original")
    product_id = fields.Many2one("product.product", string="Producto", related="wms_transfer_line_id.product_id", store=True)
    qty_demand = fields.Integer(string="Demanda Inicial", related="wms_transfer_line_id.qty_demand", store=True)
    uxb = fields.Integer(string="UxB Original", related="wms_transfer_line_id.uxb", store=True)
    bultos = fields.Float(string="Bultos", related="wms_transfer_line_id.bultos", store=True)
    #MODIFICAR LAS CANTIDADES PARA LA NUEVA TAREA
    qty_slip = fields.Integer(string="Disponible para lanzar la tarea")
    