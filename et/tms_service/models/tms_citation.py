# -*- coding: utf-8 -*-
from odoo import models, fields, api, _
from odoo.exceptions import ValidationError
import base64
import io
from datetime import datetime, time

import xlsxwriter

class TmsCitation(models.Model):
    _name = "tms.citation"
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _description = "Ruteo Citación"
    _order = "date desc, id desc"

    name = fields.Char(string="Número", required=True, copy=False, index=True, default=lambda self: _("New"), tracking=True)
    tms_roadmap_ids = fields.One2many("tms.roadmap", "citation_id", string="Hojas de Rutas", index=True, tracking=True)
    tms_roadmap_citation_ids = fields.Many2many('tms.roadmap', string='Hojas de Ruta', compute="_compute_tms_roadmap_count", store=False)
    tms_roadmap_citation_count = fields.Integer(string="Cantidad de Hojas de Ruta", compute="_compute_tms_roadmap_count", store=True, tracking=True)
    date = fields.Date(string="Fecha", required=True, default=fields.Date.context_today, index=True, tracking=True)
    mes = fields.Char(string="Mes", compute="_compute_mes", store=True, index=True, tracking=True)
    empresa_id = fields.Many2one("delivery.carrier", string="Empresa", domain="[('active', '=', True)]", required=True, index=True, tracking=True)
    transport_id = fields.Many2one("tms.transport", string="Vehículo", required=True, index=True, tracking=True)
    transport_type_id = fields.Many2one("tms.transport.type", string="Tipo de Vehículo", tracking=True)
    patente_tractor = fields.Char(string="Patente Tractor", tracking=True)
    patente_semi = fields.Char(string="Patente Semi", tracking=True)
    service_id = fields.Many2one("tms.service", string="Servicio", required=True, index=True, tracking=True)
    area = fields.Selection(string="Área", selection=[
        ("pg", "Pedidos Generales"),
        ("gc", "Grandes Cadenas"),
        ("millan", "Millan"),
        ("other", "Otro"),
    ], required=True, default="pg", tracking=True)
    # Para mostrarlo lindo en UI, después en la vista usás widget="float_time"
    hour_citation = fields.Float(string="Hora Citación", required=True, default=7, tracking=True)
    hour_arrival = fields.Float(string="Hora Llegada", default=14, tracking=True)
    hiring_id = fields.Many2one("tms.hiring", string="Contratación", tracking=True)
    observations = fields.Text(string="Observaciones", tracking=True)
    # En la planilla 'Btos G.C' viene con decimales (ej 35.67), por eso Float.
    total_bulk = fields.Float(string="T. Cantidad de Bultos", compute="_compute_total_bulk", tracking=True)
    total_bulk_verified = fields.Float(string="T. Cantidad de Bultos Pickeados", compute="_compute_total_bulk", store=True, tracking=True)
    percentage_verified = fields.Float(string="Porcentaje Verificado", compute="_compute_percentage_verified", store=True, tracking=True)
    amount_service = fields.Float(string="Importe del Servicio", tracking=True)    
    state = fields.Selection(
        [
            ("draft", "Borrador"),
            ("pending", "Pendiente"),
            ("completed", "Despachado"),
            ("canceled", "Cancelado"),
        ],
        string="Estado",
        default="draft",
        required=True,
        index=True,
        tracking=True,
    )
    extra_hours = fields.Float(string="Horas Extra", tracking=True)
    tolls_quantity = fields.Integer(string="Cantidad de Peajes", tracking=True)
    tolls_amount = fields.Float(string="Importe de Peajes", tracking=True)
    
    # amount_stock_valued = fields.Float(string="Valoración de Stock Facturado", compute="_compute_amount_stock_valued", tracking=True)
    # def _compute_amount_stock_valued(self):
    #     for rec in self:
    #         amount = 0.0
    #         for roadmap in rec.tms_roadmap_ids:
    #             for line in roadmap.tms_roadmap_line_ids:
    #                 if line.stock_move_id and line.stock_move_id.product_id and line.stock_move_id.product_id.type == "product":
    #                     amount += line.stock_move_id.product_uom_qty * line.stock_move_id.product_id.standard_price
    #         rec.amount_stock_valued = amount

    def _compute_tms_roadmap_count(self):
        for rec in self:
            rec.tms_roadmap_citation_ids = rec.tms_roadmap_ids
            rec.tms_roadmap_citation_count = len(rec.tms_roadmap_citation_ids)

    @api.depends("tms_roadmap_ids.total_bulk_defendant", "tms_roadmap_ids.total_bulk_picking")
    def _compute_total_bulk(self):
        for rec in self:
            rec.total_bulk = 0
            rec.total_bulk_verified = 0
            for roadmap in rec.tms_roadmap_ids:
                rec.total_bulk += roadmap.total_bulk_defendant
                rec.total_bulk_verified += roadmap.total_bulk_picking

    @api.depends("total_bulk", "total_bulk_verified")
    def _compute_percentage_verified(self):
        for rec in self:
            if rec.total_bulk > 0 and rec.total_bulk_verified > 0:
                rec.percentage_verified = (rec.total_bulk_verified / rec.total_bulk) * 100
            else:
                rec.percentage_verified = 0.0
    

    @api.depends("date")
    def _compute_mes(self):
        for rec in self:
            if rec.date:
                d = fields.Datetime.to_datetime(rec.date)
                rec.mes = f"{d.month:02d}/{d.year}"
            else:
                rec.mes = False

    @api.constrains("hour_citation", "hour_arrival")
    def _check_hours(self):
        for rec in self:
            for fname in ("hour_citation", "hour_arrival"):
                v = rec[fname]
                if v is not False and v is not None and (v < 0.0 or v >= 24.0):
                    raise ValidationError(_("La hora debe estar entre 0 y 24."))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("name", _("New")) == _("New"):
                vals["name"] = self.env["ir.sequence"].next_by_code("tms.citation") or _("New")
        return super().create(vals_list)
    
    @api.onchange("transport_id")
    def _onchange_transport_id(self):
        if self.transport_id:
            self.transport_type_id = self.transport_id.transport_type_id
            self.patente_tractor = self.transport_id.patente_trc
            self.patente_semi = self.transport_id.patente_semi
        else:
            self.transport_type_id = False
            self.patente_tractor = False
            self.patente_semi = False

    def action_post(self):
        for rec in self:
            if rec.state == "canceled":
                raise ValidationError(_("No se pueden publicar hojas de ruta canceladas."))
            rec.state = "pending"
            rec.message_post(body=_("La hoja de ruta ha sido publicada."))
            rec.tms_roadmap_ids.write({"state": "pending"})
            
    def action_draft(self):
        for rec in self:
            if rec.state == "canceled":
                raise ValidationError(_("No se pueden poner en borrador hojas de ruta canceladas."))
            rec.state = "draft"
            rec.message_post(body=_("La hoja de ruta ha sido puesta en borrador."))
            rec.tms_roadmap_ids.write({"state": "draft"})

    def action_cancel(self):
        for rec in self:
            if rec.state == "canceled":
                raise ValidationError(_("La hoja de ruta ya está cancelada."))
            rec.state = "canceled"
            rec.message_post(body=_("La hoja de ruta ha sido cancelada."))
            rec.tms_roadmap_ids.write({"state": "canceled"})
            
    def action_completed(self):
        for rec in self:
            if rec.state == "completed":
                raise ValidationError(_("No se pueden completar hojas de ruta ya completadas."))
            elif rec.state == "canceled":
                raise ValidationError(_("No se pueden completar hojas de ruta canceladas."))
            rec.state = "completed"
            rec.message_post(body=_("La hoja de ruta ha sido completada."))
            rec.tms_roadmap_ids.write({"state": "completed"})
            
    def action_view_tms_roadmaps(self):
        self.ensure_one()
        if not self.tms_roadmap_ids:
            raise ValidationError(_("No hay hojas de ruta asociadas a esta citación."))
        if len(self.tms_roadmap_ids) == 1:
            return {
                "name": _("Hoja de Ruta"),
                "type": "ir.actions.act_window",
                "res_model": "tms.roadmap",
                "view_mode": "form",
                "res_id": self.tms_roadmap_ids.id,
                "context": {"default_citation_id": self.id},
            }
        else:
            return {
                "name": _("Hojas de Ruta"),
                "type": "ir.actions.act_window",
                "res_model": "tms.roadmap",
                "view_mode": "tree,form",
                "domain": [("id", "in", self.tms_roadmap_ids.ids)],
                "context": {"default_citation_id": self.id},
            }
            
            
    #--------------------------------
    #
    #       EXCEL-IMPORT
    #--------------------------------
        
    def _write_float_time(self, sheet, row, col, value, cell_format):
        """
        Odoo guarda las horas como float:
            7.0   = 07:00
            18.5  = 18:30

        Excel maneja las horas como fracción del día:
            1 día = 1
            1 hora = 1 / 24
        """
        if value is False or value is None:
            sheet.write_blank(row, col, None, cell_format)
            return

        sheet.write_number(row, col, float(value) / 24.0, cell_format)


    def _selection_label(self, field_name, value):
        if not value:
            return ""
        selection = dict(self._fields[field_name].selection)
        return selection.get(value, value)


    def print_citation_report(self):
        citations = self

        if not citations:
            active_ids = self.env.context.get("active_ids", [])
            citations = self.browse(active_ids)

        if not citations:
            raise ValidationError(_("Debe seleccionar al menos una citación."))

        citations = self.search(
            [("id", "in", citations.ids)],
            order="date desc, id desc"
        )

        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output, {"in_memory": True})
        sheet = workbook.add_worksheet("Citaciones")

        # =========================
        # FORMATOS
        # =========================
        header_format = workbook.add_format({
            "bold": True,
            "border": 1,
            "align": "center",
            "valign": "vcenter",
            "bg_color": "#D9EAF7",
        })

        text_format = workbook.add_format({
            "border": 1,
            "valign": "vcenter",
        })

        center_format = workbook.add_format({
            "border": 1,
            "align": "center",
            "valign": "vcenter",
        })

        date_format = workbook.add_format({
            "border": 1,
            "num_format": "dd/mm/yyyy",
            "align": "center",
            "valign": "vcenter",
        })

        hour_format = workbook.add_format({
            "border": 1,
            "num_format": "hh:mm",
            "align": "center",
            "valign": "vcenter",
        })

        extra_hour_format = workbook.add_format({
            "border": 1,
            "num_format": "[h]:mm",
            "align": "center",
            "valign": "vcenter",
        })

        number_format = workbook.add_format({
            "border": 1,
            "num_format": "0",
            "align": "center",
            "valign": "vcenter",
        })

        # =========================
        # COLUMNAS
        # =========================
        headers = [
            "Fecha",
            "Empresa",
            "Tipo de Vehículo",
            "Patente Semi",
            "Hora de Inicio",
            "Hora Llegada",
            "Horas Extra",
            "Cantidad de Peajes",
            "Observaciones",
            "Servicio",
            "Contratación",
            "Estado",
            "Número",
        ]

        for col, header in enumerate(headers):
            sheet.write(0, col, header, header_format)

        sheet.freeze_panes(1, 0)
        sheet.autofilter(0, 0, 0, len(headers) - 1)

        # Anchos parecidos a tu Excel
        sheet.set_column("A:A", 12)
        sheet.set_column("B:B", 18)
        sheet.set_column("C:C", 20)
        sheet.set_column("D:D", 16)
        sheet.set_column("E:G", 14)
        sheet.set_column("H:H", 18)
        sheet.set_column("I:I", 30)
        sheet.set_column("J:J", 22)
        sheet.set_column("K:K", 18)
        sheet.set_column("L:L", 14)
        sheet.set_column("M:M", 14)

        # =========================
        # DATOS
        # =========================
        row = 1

        for rec in citations:
            # Fecha
            if rec.date:
                date_value = datetime.combine(rec.date, time.min)
                sheet.write_datetime(row, 0, date_value, date_format)
            else:
                sheet.write_blank(row, 0, None, date_format)

            sheet.write(row, 1, rec.empresa_id.name or "", text_format)
            sheet.write(row, 2, rec.transport_type_id.name or "", text_format)
            sheet.write(row, 3, rec.patente_semi or "", text_format)

            # Horas en formato real de Excel
            self._write_float_time(sheet, row, 4, rec.hour_citation, hour_format)
            self._write_float_time(sheet, row, 5, rec.hour_arrival, hour_format)
            self._write_float_time(sheet, row, 6, rec.extra_hours, extra_hour_format)

            sheet.write_number(row, 7, rec.tolls_quantity or 0, number_format)
            sheet.write(row, 8, rec.observations or "", text_format)

            sheet.write(row, 9, rec.service_id.name or "", text_format)
            sheet.write(row, 10, rec.hiring_id.name or "", text_format)
            sheet.write(row, 11, self._selection_label("state", rec.state), center_format)
            sheet.write(row, 12, rec.name or "", center_format)

            row += 1

        workbook.close()
        output.seek(0)

        filename = "reporte_citaciones.xlsx"

        attachment = self.env["ir.attachment"].create({
            "name": filename,
            "type": "binary",
            "datas": base64.b64encode(output.read()),
            "res_model": self._name,
            "res_id": citations[0].id if len(citations) == 1 else False,
            "mimetype": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        })

        return {
            "type": "ir.actions.act_url",
            "url": "/web/content/%s?download=true" % attachment.id,
            "target": "self",
        }