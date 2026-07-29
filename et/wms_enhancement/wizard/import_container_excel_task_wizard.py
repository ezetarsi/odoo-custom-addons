# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
import base64, re
from collections import defaultdict
from io import BytesIO
from openpyxl import load_workbook
import logging
_logger = logging.getLogger(__name__)


class ImportContainerExcelTaskWizard(models.TransientModel):
    _name = 'import.container.excel.task.wizard'
    _description = 'Wizard: Importar Contenedores desde Excel en Tareas'

    wms_transfer_id = fields.Many2one('wms.transfer', string='Transferencia', required=True)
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
        _logger.warning("Extracting container code from: %s", raw_text)
        if not raw_text:
            return False
        text = str(raw_text).strip()
        if ':' in text:
            text = text.split(':', 1)[1]
        if '/' in text:
            text = text.split('/', 1)[0]
        text = text.strip()
        _logger.warning("Extracted container code: %s", text)
        return text or False
    
    def _get_or_create_transfer_line(self, product):
        """
        Busca la línea de transferencia del producto.
        Si no existe, la crea.
        """
        transfer_line = self.env['wms.transfer.line'].search([
            ('transfer_id', '=', self.wms_transfer_id.id),
            ('product_id', '=', product.id),
        ], order='id asc', limit=1)

        created = False

        if not transfer_line:
            uxb = (
                product.packaging_ids[:1].qty
                if product.packaging_ids
                else 1.0
            )

            transfer_line = self.env['wms.transfer.line'].create({
                'transfer_id': self.wms_transfer_id.id,
                'product_id': product.id,
                'qty_pending': 0.0,
                'qty_demand': 0.0,
                'invoice_state': 'no',
                'state': 'pending',
                'uxb': uxb,
                'bultos': 0.0,
            })
            created = True
        return transfer_line, created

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
            if 'ITEM CODE' in row_text_upper and 'CTNS' in row_text_upper:
                header_rows.append(r)

            CONTAINER_CODE_COL = 1
            # Fila CONTAINER A#/B#...
            if any('CONTAINER' in v for v in row_text_upper):
                cont_cell = (
                    row_vals_raw[CONTAINER_CODE_COL]
                    if len(row_vals_raw) > CONTAINER_CODE_COL
                    else None
                )
                cont_code = self._extract_container_code(cont_cell) if cont_cell else False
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
        created_wms_task_ids = []
        # Productos importados en todo el Excel.
        # Se usa para actualizar cada transfer_line una sola vez.
        imported_product_map = {}
        # -------- 2) Recorrer CADA CONTENEDOR (A, B, ...) --------
        header_rows = sorted(header_rows)
        container_rows = sorted(container_rows, key=lambda x: x['row'])
        prev_container_row = 0

        for cont in container_rows:
            cont_row = cont['row']
            cont_code = cont['code']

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
            #if cont_code:
            wms_task = self.env['wms.task'].search([('container', '=', cont_code)], limit=1)
            if wms_task:
                raise UserError(_("Ya existe una tarea con el contenedor '%s'. Verifique que el contenedor no esté repetido en el archivo o que no exista previamente en Odoo.") % cont_code)

            # ---- Crear contenedor ----
            vals_wms_task = {
                'license': license_number,
                'date_start': self.fecha_llegada if self.fecha_llegada else fields.Date.today(),
                'dispatch': self.nro_despacho if self.nro_despacho else False,
                'container': cont_code,
                'partner_id': self.wms_transfer_id.partner_id.id if self.wms_transfer_id.partner_id else False, 
                'partner_address_id': self.wms_transfer_id.partner_address_id.id if self.wms_transfer_id.partner_address_id else False,
                'type': 'reception',
                'transfer_id': self.wms_transfer_id.id if self.wms_transfer_id else False
            }
            wms_task = self.env['wms.task'].create(vals_wms_task)
            created_wms_task_ids.append(wms_task.id)

            # ---- Crear líneas del contenedor ----
            # --------------------------------------------------
            # AGRUPAR LAS FILAS DEL CONTENEDOR POR PRODUCTO
            # --------------------------------------------------
            container_product_map = {}
            missing_codes = []

            for r in range(start_row, end_row + 1):
                sb_val = (
                    ws.cell(row=r, column=col_sb_code).value
                    if col_sb_code
                    else None
                )

                sb_code = self._normalize_code(sb_val)

                if not sb_code:
                    continue

                product = self.env['product.product'].search([
                    ('default_code', '=', sb_code)
                ], limit=1)

                if not product:
                    missing_codes.append(sb_code)
                    continue

                qty_cantidad = (
                    ws.cell(row=r, column=col_pcs).value
                    if col_pcs
                    else 0
                )
                qty_cantidad = self._to_float(qty_cantidad)

                if qty_cantidad <= 0:
                    continue

                if product.id not in container_product_map:
                    container_product_map[product.id] = {
                        'product': product,
                        'quantity': 0.0,
                    }

                # Si el producto aparece varias veces en el contenedor,
                # se suman las cantidades.
                container_product_map[product.id]['quantity'] += qty_cantidad


            if missing_codes:
                missing_txt = ', '.join(sorted(set(missing_codes)))

                raise UserError(_(
                    "En el bloque del contenedor %s los siguientes 'SB CODE' "
                    "no se encontraron como productos en Odoo (default_code):\n%s"
                ) % (
                    cont_code,
                    missing_txt,
                ))


            # --------------------------------------------------
            # CREAR UNA SOLA TASK LINE POR PRODUCTO
            # --------------------------------------------------
            for product_id, product_data in container_product_map.items():
                product = product_data['product']
                total_quantity = product_data['quantity']

                transfer_line, transfer_line_created = (
                    self._get_or_create_transfer_line(product)
                )

                uxb = (
                    transfer_line.uxb
                    or (
                        product.packaging_ids[:1].qty
                        if product.packaging_ids
                        else 1.0
                    )
                )

                self.env['wms.task.line'].create({
                    'task_id': wms_task.id,
                    'transfer_line_id': transfer_line.id,
                    'product_id': product.id,
                    'uxb': uxb,
                    'quantity': total_quantity,
                })

                # Acumular solamente lo importado en este archivo.
                if product_id not in imported_product_map:
                    imported_product_map[product_id] = {
                        'product': product,
                        'transfer_line': transfer_line,
                        'total_qty': 0.0,
                        'containers': set(),
                        'transfer_line_created': False,
                    }

                imported_product_map[product_id]['total_qty'] += total_quantity
                imported_product_map[product_id]['containers'].add(cont_code)

                if transfer_line_created:
                    imported_product_map[product_id][
                        'transfer_line_created'
                    ] = True

            # Actualizar límite para el próximo bloque.
            prev_container_row = cont_row

            # --------------------------------------------------
            # 1) AGRUPAR POR PRODUCTO
            # --------------------------------------------------
            product_map = {}

            for wms_task in self.wms_transfer_id.task_ids:
                for line in wms_task.task_line_ids:
                    if not line.product_id:
                        continue

                    product_id = line.product_id.id
                    if product_id not in product_map:
                        product_map[product_id] = {
                            'product': line.product_id,
                            'total_qty': 0.0,
                            'containers': set(),
                        }

                    product_map[product_id]['total_qty'] += (line.quantity or 0.0)

                    if wms_task.container:
                        product_map[product_id]['containers'].add(str(wms_task.container))


            # --------------------------------------------------
            # 2) CREAR LÍNEAS FALTANTES
            # --------------------------------------------------
            for product_id, data in product_map.items():
                product = data['product']
                total_qty = data['total_qty']

                transfer_line = self.env['wms.transfer.line'].search([
                    ('transfer_id', '=', self.wms_transfer_id.id),
                    ('product_id', '=', product_id)
                ], limit=1)

                if not transfer_line:
                    uxb = product.packaging_ids[:1].qty if product.packaging_ids else 1.0

                    self.env['wms.transfer.line'].create({
                        'transfer_id': self.wms_transfer_id.id,
                        'product_id': product_id,
                        'qty_pending': 0.0,
                        'qty_demand': 0.0,
                        'invoice_state': 'no',
                        'state': 'pending',
                        'uxb': uxb,
                        'bultos': (total_qty / uxb) if uxb else 0.0,
                    })
                    
                    self.wms_transfer_id.message_post(body=_(
                        "%s el producto <b>%s</b>.<br/>"
                        "Cantidad importada total: <b>%s</b><br/>"
                        "Demanda antes: <b>%s</b><br/>"
                        "Demanda después: <b>%s</b><br/>"
                        "Pendiente antes: <b>%s</b><br/>"
                        "Pendiente después: <b>%s</b><br/>"

                        "Contenedor(es): <b>%s</b>"
                    ) % (
                        "Se creó",
                        product.display_name,
                        total_qty,
                        qty_demand_before,
                        new_qty_demand,
                        qty_pending_before,
                        new_qty_pending,
                        containers,
                    ))

            # --------------------------------------------------
            # 3) EDITAR UNA SOLA VEZ POR PRODUCTO
            # --------------------------------------------------
            for product_id, data in product_map.items():
                product = data['product']
                total_qty = data['total_qty']
                containers = ', '.join(sorted(data['containers'])) or '-'

                transfer_line = self.env['wms.transfer.line'].search([
                    ('transfer_id', '=', self.wms_transfer_id.id),
                    ('product_id', '=', product_id)
                ], limit=1)

                if not transfer_line:
                    continue

                qty_pending_before = transfer_line.qty_pending or 0.0
                qty_demand_before = transfer_line.qty_demand or 0.0
                new_qty_pending = max(qty_pending_before - total_qty, 0.0)
                overflow = max(total_qty - qty_pending_before, 0.0)
                # según tu lógica, lo que excede pending pasa a demand
                new_qty_demand = qty_demand_before + overflow

                transfer_line.write({
                    'qty_pending': new_qty_pending,
                    'qty_demand': new_qty_demand,
                })
                
                if overflow > 0:
                    self.wms_transfer_id.message_post(body=_(
                        "%s el producto <b>%s</b>.<br/>"
                        "Cantidad importada total: <b>%s</b><br/>"
                        "Demanda antes: <b>%s</b><br/>"
                        "Demanda después: <b>%s</b><br/>"
                        "Pendiente antes: <b>%s</b><br/>"
                        "Pendiente después: <b>%s</b><br/>"
                        "Contenedor(es): <b>%s</b>"
                    ) % (
                        "Se actualizó",
                        product.display_name,
                        total_qty,
                        qty_demand_before,
                        new_qty_demand,
                        qty_pending_before,
                        new_qty_pending,
                        containers,
                    ))


        # --------------------------------------------------
        # ACTUALIZAR CADA TRANSFER LINE UNA SOLA VEZ
        # --------------------------------------------------
        for product_id, data in imported_product_map.items():
            product = data['product']
            transfer_line = data['transfer_line']
            total_qty = data['total_qty']
            containers = ', '.join(sorted(data['containers'])) or '-'
            qty_pending_before = transfer_line.qty_pending or 0.0
            qty_demand_before = transfer_line.qty_demand or 0.0
            new_qty_pending = max(qty_pending_before - total_qty, 0.0)
            overflow = max(total_qty - qty_pending_before, 0.0)
            new_qty_demand = qty_demand_before + overflow

            transfer_line.write({
                'qty_pending': new_qty_pending,
                'qty_demand': new_qty_demand,
            })

            action_text = (
                "Se creó"
                if data['transfer_line_created']
                else "Se actualizó"
            )

            self.wms_transfer_id.message_post(body=_(
                "%s la línea del producto <b>%s</b>.<br/>"
                "Cantidad importada total: <b>%s</b><br/>"
                "Demanda antes: <b>%s</b><br/>"
                "Demanda después: <b>%s</b><br/>"
                "Pendiente antes: <b>%s</b><br/>"
                "Pendiente después: <b>%s</b><br/>"
                "Contenedor(es): <b>%s</b>"
            ) % (
                action_text,
                product.display_name,
                total_qty,
                qty_demand_before,
                new_qty_demand,
                qty_pending_before,
                new_qty_pending,
                containers,
            ))

        self.update_transfer_line()
        # -------- 3) Volver mostrando los contenedores importados en tareas --------
        if not created_wms_task_ids:
            raise UserError(_("No se creó ningún contenedor desde el archivo."))

        return {
            'type': 'ir.actions.act_window',
            'res_model': 'wms.task',
            'view_mode': 'tree,form',
            'domain': [('id', 'in', created_wms_task_ids)],
            'target': 'current',
            'name': _('Contenedores Importados en Tareas'),
        }
        
    def update_transfer_line(self):
        """Actualiza las líneas de transferencia asociadas a la transferencia seleccionada.
        """
        self.ensure_one()
        self.wms_transfer_id.action_update_wms_transfer_lines()

