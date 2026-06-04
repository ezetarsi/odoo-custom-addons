# -*- coding: utf-8 -*-

from odoo import fields, models, _
from odoo.exceptions import UserError
import base64
from io import BytesIO
from openpyxl import load_workbook
import logging
_logger = logging.getLogger(__name__)


class ImportTmsRoadmapLineWizard(models.TransientModel):
    _name = "import.tms.roadmap.line.wizard"
    _description = "Wizard: Importar líneas de Hoja de Ruta desde Excel"

    tms_roadmap_id = fields.Many2one(
        "tms.roadmap",
        string="Hoja de Ruta",
        required=True,
    )

    file = fields.Binary(
        string="Archivo Excel",
        required=True,
    )

    def _clean_text(self, value):
        if value in (None, ""):
            return False
        return str(value).strip()

    def _to_float(self, value):
        if value in (None, ""):
            return 0.0

        if isinstance(value, str):
            value = value.strip()

            # Soporta formato argentino: 1.234,50
            if "," in value:
                value = value.replace(".", "").replace(",", ".")

        try:
            return float(value)
        except Exception:
            return 0.0

    def _find_header_row(self, ws):
        """
        Busca la fila de encabezados.
        Espera columnas parecidas a las de la pantalla:
        Ind. de Ruta, Tipo, Cliente, Dirección, Zona, Bultos Demandados...
        """
        for row in range(1, ws.max_row + 1):
            values = []

            for col in range(1, ws.max_column + 1):
                val = ws.cell(row=row, column=col).value
                if val:
                    values.append(str(val).strip().upper())

            if not values:
                continue

            if "IND. DE RUTA" in values and "CLIENTE" in values:
                return row

        return False

    def _get_columns(self, ws, header_row):
        columns = {}

        for col in range(1, ws.max_column + 1):
            val = ws.cell(row=header_row, column=col).value
            if not val:
                continue

            key = str(val).strip().upper()
            columns[key] = col

        return columns

    def _get_cell(self, ws, row, col):
        if not col:
            return False
        return ws.cell(row=row, column=col).value

    def _map_tipo(self, tipo_excel):
        tipo_excel = (tipo_excel or "").strip().lower()

        if tipo_excel in ["entrega", "delivery"]:
            return "delivery"

        if tipo_excel in ["retiro", "pickup"]:
            return "pickup"

        return "delivery"

    def import_data(self):
        self.ensure_one()

        if not self.file:
            raise UserError(_("Debe adjuntar un archivo Excel."))

        try:
            data = base64.b64decode(self.file)
            wb = load_workbook(BytesIO(data), data_only=True)
        except Exception as e:
            raise UserError(_(
                "No se pudo leer el archivo Excel.\n"
                "Verifique que sea un .xlsx válido.\n\n"
                "Detalle técnico: %s"
            ) % e)

        ws = wb.active

        header_row = self._find_header_row(ws)
        if not header_row:
            raise UserError(_(
                "No se encontró la fila de encabezados.\n\n"
                "El Excel debe tener al menos las columnas:\n"
                "Ind. de Ruta, Cliente, Dirección, Tipo, Ind. Vuelta-Ruta, "
                "Bultos Demandados y Bultos Pickeados."
            ))

        columns = self._get_columns(ws, header_row)
        col_tarea = columns.get("N° PEDIDO")
        col_ind_vuelta = columns.get("IND. DE RUTA")
        col_cliente = columns.get("CLIENTE")
        col_direccion = columns.get("DIRECCIÓN") or columns.get("DIRECCION")
        col_bultos_demandados = columns.get("BULTOS DEMANDADOS")
        col_bultos_pickeados = columns.get("BULTOS PICKEADOS")

        required_cols = {
            "ind_ruta": col_ind_vuelta,
            "cliente": col_cliente,
            "direccion": col_direccion,
            "bultos_demandados": col_bultos_demandados,
            "pedido": col_tarea,
            "bultos_pickeados": col_bultos_pickeados,
        }

        missing_cols = [
            name for name, col in required_cols.items() #EJEMPLO
            if not col
        ]

        if missing_cols:
            raise UserError(_(
                "Faltan estas columnas en el Excel:\n%s"
            ) % ", ".join(missing_cols))

        roadmap = self.tms_roadmap_id
        RoadmapLine = self.env["tms.roadmap.line"]

        vals_to_create = []
        for row in range(header_row + 1, ws.max_row + 1):
            pedido = self._clean_text(self._get_cell(ws, row, col_tarea))
            ind_ruta = self._clean_text(self._get_cell(ws, row, col_ind_vuelta))
            cliente = self._clean_text(self._get_cell(ws, row, col_cliente))
            if cliente and "," in cliente:
                cliente = cliente.split(",")[0].strip()
            direccion = self._clean_text(self._get_cell(ws, row, col_direccion))
            bulk_defendant = self._to_float(self._get_cell(ws, row, col_bultos_demandados))
            bulk_picking = self._to_float(self._get_cell(ws, row, col_bultos_pickeados))

            # Saltar filas totalmente vacías
            if not any([pedido, ind_ruta, cliente, direccion, bulk_defendant, bulk_picking]):
                continue
                
            ind_ruta = str(ind_ruta).replace(".0", "").strip() if ind_ruta else ""
            if not ind_ruta or ind_ruta not in ["1", "2", "3", "4", "5", "6"]:
                ind_ruta = "1"

            vals = {
                "roadmap_id": roadmap.id,
                "direction": direccion,
                "in_ruta": ind_ruta,
                "bulk_defendant": bulk_defendant,
                "bulk_picking": bulk_picking,
            }            

            if cliente:
                partner = self.env["res.partner"].search([("name", "=ilike", cliente)], limit=1)
                vals["partner_id"] = partner.id if partner else False
                
            if pedido == 'MUESTRAS':
                type_roadmap = 'samples'
            elif pedido == 'RETIRO':
                type_roadmap = 'pickup'
            else:
                type_roadmap = 'delivery'
                wms_task = self.env["wms.task"].search([("name", "=ilike", pedido)], limit=1)    
                if wms_task:
                    vals["wms_task_id"] = wms_task.id
                    stock_picking = self.env["tms.stock.picking"].search([('wms_task_id', '=', wms_task.id)], limit=1)
                    if stock_picking:
                        vals["tms_stock_picking_id"] = stock_picking.id       

            vals["type_roadmap"] = type_roadmap
            vals_to_create.append(vals)

        if not vals_to_create:
            raise UserError(_("No se encontraron líneas válidas para importar."))
        
        _logger.info("Importando %s líneas de Hoja de Ruta para la hoja de ruta %s (ID: %s)", len(vals_to_create), roadmap.name, roadmap.id)

        lines = RoadmapLine.create(vals_to_create)
        _logger.info("Se importaron %s líneas de Hoja de Ruta desde Excel para la hoja de ruta %s (ID: %s)", len(lines), roadmap.name, roadmap.id)
        roadmap.message_post(body=_(
            "Se importaron <b>%s</b> líneas de Hoja de Ruta desde Excel."
        ) % len(lines))
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Éxito',
                'message': 'Se importaron <b>%s</b> líneas de Hoja de Ruta desde Excel.' % len(lines),
                'type': 'success',
                'sticky': False,
                'next': {
                    #cerrar el wizard
                    'type': 'ir.actions.act_window_close', #ejemplo de acción para cerrar el wizard
                }
            }
        }