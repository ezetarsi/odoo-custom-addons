# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
import base64, re
from io import BytesIO
from openpyxl import load_workbook


class ImportContainerExcelWizard(models.TransientModel):
    _name = 'import.container.excel.wizard'
    _description = 'Wizard: Importar Contenedores desde Excel'

    file = fields.Binary(string='Archivo Excel', required=True)
    nro_despacho = fields.Char(string='N° Despacho')
    fecha_llegada = fields.Date(string='ETA')

    # ----------------- HELPERS -----------------
    def _find_license_number(self, ws):
        """Busca 'LIC. 22508' en cualquier celda y devuelve '22508'."""
        max_row = ws.max_row
        max_col = ws.max_column
        for r in range(1, max_row + 1):
            for c in range(1, max_col + 1):
                val = ws.cell(row=r, column=c).value
                if not val:
                    continue
                text = str(val).upper()
                m = re.search(r'LIC\.\s*(\d+(?:-\d+)?)', text)
                if m:
                    return m.group(1)
        return False

    def _normalize_code(self, value):
        """Convierte números/strings a código sin decimales tipo '56078'."""
        if value in (None, ''):
            return False
        if isinstance(value, float):
            if value.is_integer():
                return str(int(value))
            return str(int(value))
        return str(value).strip()

    def _to_float(self, value):
        if value in (None, ''):
            return 0.0
        try:
            return float(value)
        except Exception:
            return 0.0

    def _extract_container_code(self, raw_text):
        """
        De algo como 'CONTAINER A#:JXLU4330628/A4250077459'
        devuelve 'JXLU4330628'.
        """
        if not raw_text:
            return False
        text = str(raw_text).strip()
        if ':' in text:
            text = text.split(':', 1)[1]
        if '/' in text:
            text = text.split('/', 1)[0]
        text = text.strip()
        return text or False

    # ----------------- IMPORT PRINCIPAL -----------------
    def import_data(self):
        self.ensure_one()

        if not self.file:
            raise UserError(_("Debe adjuntar un archivo de Excel."))
        try:
            data = base64.b64decode(self.file)
        except Exception as e:
            raise UserError(_("No se pudo decodificar el archivo.\nDetalle técnico: %s") % e)
        try:
            wb = load_workbook(BytesIO(data), data_only=True)
        except Exception as e:
            raise UserError(_("No se pudo leer el archivo Excel (.xlsx).\n"
                            "Asegúrese de que el archivo sea un .xlsx válido.\n"
                            "Detalle técnico: %s") % e)
        sheetnames = wb.sheetnames or []
        if not sheetnames:
            raise UserError(_(
                "El archivo Excel no contiene hojas válidas.\n"
                "Verifique que no esté vacío, dañado o que realmente sea un archivo .xlsx."
            ))

        # Tomamos la hoja 'PACKING LIST' si existe, si no la activa
        sheet_name = 'PACKING LIST' if 'PACKING LIST' in wb.sheetnames else wb.sheetnames[0]
        ws = wb[sheet_name]

        max_row = ws.max_row
        max_col = ws.max_column

        # -------- 1) Detectar TODOS los headers y TODOS los CONTAINER --------
        header_rows = []     # filas donde está ITEM CODE / CTNS
        container_rows = []  # lista de dicts {'row': r, 'code': 'JXLU4330628'}

        for r in range(1, max_row + 1):
            row_vals_raw = [
                ws.cell(row=r, column=c).value
                for c in range(1, max_col + 1)
            ]
            row_text_upper = [
                str(v).strip().upper()
                for v in row_vals_raw if v not in (None, '')
            ]

            if not row_text_upper:
                continue

            # Header de bloque
            if 'CODIGO CAJA' in row_text_upper and 'CTNS' in row_text_upper:
                header_rows.append(r)

            # Fila CONTAINER A#/B#... solo en columna B
            cell_b = ws.cell(row=r, column=2).value
            cell_b_text = str(cell_b).strip().upper() if cell_b not in (None, '') else ''

            if 'CONTAINER' in cell_b_text:
                cont_code = self._extract_container_code(cell_b) if cell_b else False
                container_rows.append({'row': r, 'code': cont_code})

        if not header_rows or not container_rows:
            raise UserError(_("No se encontraron bloques de contenedor en el archivo."))

        # Usamos el PRIMER header para mapear columnas (todas tienen el mismo layout)
        header_row_idx = header_rows[0]
        header_row = [
            ws.cell(row=header_row_idx, column=c).value
            for c in range(1, max_col + 1)
        ]
        col_by_name = {}
        for idx, val in enumerate(header_row, start=1):
            if val:
                key = str(val).strip().upper()
                col_by_name[key] = idx

        def col(name):
            return col_by_name.get(name.upper())

        col_sb_code = col('SB CODE')
        col_ctns = col('CTNS')
        col_pcs = col('PCS')

        if not col_sb_code or not col_ctns or not col_pcs:
            raise UserError(_("No se encontraron las columnas 'SB CODE', 'CTNS' y/o 'PCS' en el encabezado."))

        # N° de licencia arriba: "PACKING LIST - LIC. 22508"
        license_number = self._find_license_number(ws)
        china_purchase = self.env['china.purchase'].search([], limit=1)

        created_container_ids = []

        # -------- 2) Recorrer CADA CONTENEDOR (A, B, ...) --------
        header_rows = sorted(header_rows)
        container_rows = sorted(container_rows, key=lambda x: x['row'])
        prev_container_row = 0

        for cont in container_rows:
            cont_row = cont['row']
            cont_code = cont['code'] or '/'

            # Header correspondiente a este bloque = último header antes del CONTAINER
            header_for_block = None
            for h in header_rows:
                if h < cont_row:
                    header_for_block = h
                else:
                    break

            if not header_for_block:
                continue

            # CLAVE: arrancar después del header o después del contenedor anterior
            start_row = max(header_for_block, prev_container_row) + 1
            end_row = cont_row - 1

            # ---- Crear contenedor ----
            vals_container = {
                'name': cont_code,
                'license': license_number,
                'china_purchase': china_purchase.id if china_purchase else False,
                'eta': self.fecha_llegada if self.fecha_llegada else fields.Date.today(),
                'dispatch_number': self.nro_despacho if self.nro_despacho else False,
            }
            container = self.env['container'].create(vals_container)
            created_container_ids.append(container.id)

            # ---- Crear líneas del contenedor ----
            #line_vals_to_create = []
            #missing_codes = []
            line_vals_by_product = {}
            missing_codes = []

            for r in range(start_row, end_row + 1):
                sb_val = ws.cell(row=r, column=col_sb_code).value if col_sb_code else None
                sb_code = self._normalize_code(sb_val)

                if not sb_code:
                    continue

                # por seguridad, saltar filas que sean encabezados repetidos
                if sb_code.upper() in ['SB CODE', 'CODIGO CAJA', 'ITEM CODE', 'CONTAINER']:
                    continue

                product = self.env['product.product'].search(
                    [('default_code', '=', sb_code)], limit=1
                )
                if not product:
                    missing_codes.append(sb_code)
                    continue

                qty_bultos = ws.cell(row=r, column=col_ctns).value if col_ctns else 0
                qty_cantidad = ws.cell(row=r, column=col_pcs).value if col_pcs else 0

                product_key = product.id
                qty_send = self._to_float(qty_cantidad)
                qty_bultos_float = self._to_float(qty_bultos)

                if product_key not in line_vals_by_product:
                    line_vals_by_product[product_key] = {
                        'container': container.id,
                        'product_id': product.id,
                        'quantity_send': qty_send,
                        'bultos': qty_bultos_float,
                        'quantity_picked': 0,
                    }
                else:
                    line_vals_by_product[product_key]['quantity_send'] += qty_send
                    line_vals_by_product[product_key]['bultos'] += qty_bultos_float

            if missing_codes:
                missing_txt = ', '.join(sorted(set(missing_codes)))
                raise UserError(_(
                    "En el bloque del contenedor %s los siguientes 'SB CODE' "
                    "no se encontraron como productos en Odoo (default_code):\n%s"
                ) % (cont_code, missing_txt))

            line_vals_to_create = list(line_vals_by_product.values())

            if line_vals_to_create:
                self.env['container.line'].create(line_vals_to_create)

            # actualizar límite para el próximo bloque
            prev_container_row = cont_row

        # -------- 3) Volver mostrando los contenedores creados --------
        if not created_container_ids:
            raise UserError(_("No se creó ningún contenedor desde el archivo."))

        return {
            'type': 'ir.actions.act_window',
            'res_model': 'container',
            'view_mode': 'tree,form',
            'domain': [('id', 'in', created_container_ids)],
            'target': 'current',
            'name': _('Contenedores Importados'),
        }

