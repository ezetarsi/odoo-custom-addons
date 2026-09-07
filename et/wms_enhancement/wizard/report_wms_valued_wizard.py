from odoo import models, fields, api
from collections import defaultdict
from odoo.exceptions import ValidationError
from odoo.tools import float_round
from datetime import date, datetime
import base64
import io
import xlsxwriter, logging
_logger = logging.getLogger(__name__)


class ReportWmsValuedWizard(models.TransientModel):
    _name = 'report.wms.valued.wizard'
    _description = 'Reporte Valorizado de Transferencias WMS'

    temporada = fields.Selection(string='Temporada', selection=[
        ('t_nino_2026', 'Temporada Niño 2026'),
        ('t_nav_2026', 'Temporada Navidad 2026'),
    ], required=True, default='t_nino_2026', help='Seleccionar la temporada para el reporte')
    partner_ids = fields.Many2many(
        'res.partner',
        'report_wms_valued_wizard_partner_rel',
        'wizard_id',
        'partner_id',
        string='Clientes',
        domain=[('is_company', '=', True)],
        help='Seleccionar uno o varios clientes. Si se deja vacío, trae todos.'
    )
    parent_ids = fields.Many2many(
        'res.partner',
        'report_wms_valued_wizard_parent_rel',
        'wizard_id',
        'parent_id',
        string='Cliente Relacionado',
        help='Filtrar por empresa padre y los que pertenecen a ella',
        domain=[('company_type', '=', 'person'), ('parent_id', '!=', False)]
    )
    category_ids = fields.Many2many('product.category', string='Categorías de Producto', help='Filtrar por categorías de producto', domain=[('parent_id', '=', False)])
    option = fields.Selection(string='Opción', selection=[
        ('forline', 'Reporte por Línea de Transferencia'),
        ('fortask', 'Reporte Resumido por Transferencia'),
    ], required=True, default='forline', help='Seleccionar la opción de reporte')
    type = fields.Selection(string='Tipo de Reporte', selection=[
        ('pending', 'Pendientes de Envío'),
        ('delivered', 'Entregadas'),
        ('all', 'Todas'),
    ], required=True, default='pending', help='Seleccionar el tipo de reporte')

    @api.onchange('partner_ids')
    def _onchange_partner_ids(self):
        self.parent_ids = [(5, 0, 0)] #ejemplo para limpiar la tabla intermedia
        domain_parent_ids = [
            ('company_type', '=', 'person'),
            ('parent_id', '!=', False),
        ]

        if self.partner_ids:
            domain_parent_ids = [
                ('company_type', '=', 'person'),
                ('parent_id', 'in', self.partner_ids.ids),
            ]

        return {
            'domain': {
                'parent_ids': domain_parent_ids
            }
        }

    def _get_selection_label(self, record, field_name):
        value = record[field_name]
        if not value:
            return ''

        selection = record._fields[field_name]._description_selection(self.env)
        return dict(selection).get(value, value)

    # =========================
    # VALORIZACION
    # =========================
    def _get_price_map(self, transfer_lines):
        """Devuelve {transfer_line_id: (monto_unitario, descuento)}.

        El monto unitario y el descuento salen de la línea del pedido de venta
        asociada a la línea de transferencia. Si la línea no tiene cargado el
        sale_line_id, se busca la línea de venta por (pedido, producto).
        Para las transferencias originadas en compras se usa la línea del
        pedido de compra.
        """
        price_map = {}

        # Fuerza prefetch y evita accesos sueltos dentro del for.
        transfer_lines.mapped('sale_line_id')
        transfer_lines.mapped('purchase_line_id')

        # El descuento en la línea de compra depende del módulo instalado.
        purchase_has_discount = 'discount' in self.env['purchase.order.line']._fields

        fallback_line_ids = []

        for line in transfer_lines:
            sale_line = line.sale_line_id
            if sale_line:
                price_map[line.id] = (sale_line.price_unit or 0.0, sale_line.discount or 0.0)
                continue

            purchase_line = line.purchase_line_id
            if purchase_line:
                discount = purchase_line.discount if purchase_has_discount else 0.0
                price_map[line.id] = (purchase_line.price_unit or 0.0, discount or 0.0)
                continue

            if line.transfer_id.sale_id and line.product_id:
                fallback_line_ids.append(line.id)

        if fallback_line_ids:
            fallback_lines  = self.env['wms.transfer.line'].browse(fallback_line_ids)
            sale_orders     = fallback_lines.mapped('transfer_id.sale_id')
            products        = fallback_lines.mapped('product_id')

            sale_lines = self.env['sale.order.line'].search([
                ('order_id', 'in', sale_orders.ids),
                ('product_id', 'in', products.ids),
            ])

            sale_line_map = {}
            for sale_line in sale_lines:
                key = (sale_line.order_id.id, sale_line.product_id.id)
                if key not in sale_line_map:
                    sale_line_map[key] = sale_line

            for line in fallback_lines:
                sale_line = sale_line_map.get((line.transfer_id.sale_id.id, line.product_id.id))
                if sale_line:
                    price_map[line.id] = (sale_line.price_unit or 0.0, sale_line.discount or 0.0)

        return price_map

    def _get_subtotal(self, quantity, price_unit, discount):
        """Subtotal = cantidad * monto unitario, neto del descuento de la línea."""
        if not quantity or not price_unit:
            return 0.0

        return float_round(quantity * price_unit * (1 - (discount or 0.0) / 100.0), precision_digits=2)

    def action_generar_excel(self):
        if self.option == 'forline':
            data = self._generar_reporte_por_linea()
        else:
            data = self._generar_reporte_resumido_por_transferencia()

        return data

    def _generar_reporte_por_linea(self):
        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output, {'constant_memory': True})
        worksheet = workbook.add_worksheet('Valorizado por Línea')

        # =========================
        # FORMATOS
        # =========================
        fmt_title = workbook.add_format({
            'bold': True,
            'font_color': '#FFFFFF',
            'bg_color': '#000000',
            'align': 'center',
            'valign': 'vcenter',
            'border': 1,
            'border_color': '#FFFFFF',
        })

        fmt_header = workbook.add_format({
            'bold': True,
            'font_color': '#FFFFFF',
            'bg_color': '#000000',
            'align': 'center',
            'valign': 'vcenter',
            'border': 1,
            'border_color': '#FFFFFF',
        })
        fmt_text = workbook.add_format({'border': 1, 'align': 'left', 'valign': 'vcenter'})
        fmt_text2 = workbook.add_format({'border': 1, 'align': 'center', 'valign': 'vcenter'})
        fmt_int = workbook.add_format({'border': 1, 'align': 'center', 'valign': 'vcenter', 'num_format': '0'})
        fmt_dec2 = workbook.add_format({'border': 1, 'align': 'center', 'valign': 'vcenter', 'num_format': '0.00'})
        fmt_money = workbook.add_format({'border': 1, 'align': 'right', 'valign': 'vcenter', 'num_format': '$#,##0.00'})
        fmt_percent = workbook.add_format({'border': 1, 'align': 'center', 'valign': 'vcenter', 'num_format': '0.00'})
        # =========================
        # TITULO
        # =========================
        cantidad_col = 29
        if self.partner_ids:
            nombres_clientes = self.partner_ids.mapped('name')
            if len(nombres_clientes) <= 3:
                titulo_cliente = ', '.join(nombres_clientes)
            else:
                titulo_cliente = ', '.join(nombres_clientes[:3]) + ' +%s más' % (len(nombres_clientes) - 3)
        else:
            titulo_cliente = 'TODOS LOS CLIENTES'

        worksheet.merge_range(0, 0, 0, cantidad_col, titulo_cliente.upper(), fmt_title)
        # =========================
        # ENCABEZADOS
        # =========================
        worksheet.set_column(0, 0, 15)  # FECHA
        worksheet.set_column(1, 1, 13)  # Nro TRANSFERENCIA
        worksheet.set_column(2, 2, 15)  # TIPO
        worksheet.set_column(3, 3, 40)  # CLIENTE
        worksheet.set_column(4, 4, 40)  # DIRECCIÓN DE ENTREGA
        worksheet.set_column(5, 5, 25)  # PROVINCIA
        worksheet.set_column(6, 6, 20)  # PEDIDO VENTA/PRESELECCIÓN
        worksheet.set_column(7, 7, 10)  # CODIGO DE PRODUCTO
        worksheet.set_column(8, 8, 70)  # PRODUCTO
        worksheet.set_column(9, 9, 30)  # CATEGORÍA DE PRODUCTO
        worksheet.set_column(10, 10, 15)  # BULTO DEMANDA
        worksheet.set_column(11, 11, 10)  # UXB
        worksheet.set_column(12, 12, 15)  # DEMANDA INCIAL
        worksheet.set_column(13, 13, 18)  # MONTO UNITARIO
        worksheet.set_column(14, 14, 13)  # DESCUENTO %
        worksheet.set_column(15, 15, 20)  # SUBTOTAL
        worksheet.set_column(16, 16, 15)  # PENDIENTE
        worksheet.set_column(17, 17, 15)  # PREPARACION
        worksheet.set_column(18, 18, 15)  # PREPARADO
        worksheet.set_column(19, 19, 15)  # FACTURADO
        worksheet.set_column(20, 20, 15)  # BULTOS DISPONIBLE
        worksheet.set_column(21, 21, 15)  # DISPONIBLE PREPARACION
        worksheet.set_column(22, 22, 15)  # TAREAS
        worksheet.set_column(23, 23, 15)  # ESTADO
        worksheet.set_column(24, 24, 20)  # ESTADO FACTURA
        worksheet.set_column(25, 25, 20)  # DISPONIBILIDAD
        worksheet.set_column(26, 26, 20)  # UND. POR LLEGAR
        worksheet.set_column(27, 27, 20)  # BULTOS POR LLEGAR
        worksheet.set_column(28, 28, 20)  # FECHA DE LLEGADA
        worksheet.set_column(29, 29, 20)  # LICENCIA

        headers = [
            'FECHA',
            'Nro TRANSFERENCIA',
            'TIPO',
            'CLIENTE',
            'DIRECCIÓN DE ENTREGA',
            'PROVINCIA',
            'PEDIDO VENTA/PRESELECCIÓN',
            'CODIGO',
            'PRODUCTO',
            'CATEGORÍA DE PRODUCTO',
            'DEMANDA EN BULTO',
            'UxB',
            'DEMANDA INICIAL',
            'MONTO UNITARIO',
            'DESCUENTO %',
            'SUBTOTAL',
            'PENDIENTE',
            'PREPARACION',
            'PREPARADO',
            'FACTURADO',
            'BULTOS DISPONIBLE',
            'DISPONIBLE PREPARACION',
            'TAREAS',
            'ESTADO',
            'ESTADO DE FACTURA',
            'DISPONIBILIDAD',
            'UND. POR LLEGAR',
            'BULTOS POR LLEGAR',
            'FECHA DE LLEGADA',
            'LICENCIA',
        ]
        for col, h in enumerate(headers):
            worksheet.write(1, col, h, fmt_header)

        # =========================
        # DOMAIN DIRECTO SOBRE LINEAS
        # =========================
        row = 2
        if self.temporada == 't_nino_2026':
            date_from = datetime(2026, 3, 1, 0, 0, 0)
            date_to = datetime(2026, 9, 1, 0, 0, 0)
        elif self.temporada == 't_nav_2026':
            date_from = datetime(2026, 9, 1, 0, 0, 0)
            date_to = datetime(2027, 3, 1, 0, 0, 0)
        else:
            raise ValidationError("Temporada inválida.")

        transfer_line_domain = [
            ('transfer_id.state', '!=', 'cancel'),
            ('transfer_id.create_date', '>=', date_from),
            ('transfer_id.create_date', '<', date_to),
            ('product_id', '!=', False),
            ('qty_demand', '>', 0),
        ]

        if self.partner_ids:
            transfer_line_domain += [('transfer_id.partner_id', 'in', self.partner_ids.ids)]

        if self.parent_ids:
            transfer_line_domain += [('transfer_id.partner_address_id', 'in', self.parent_ids.ids)]

        if self.category_ids:
            transfer_line_domain += [
                '|',
                ('product_id.categ_id', 'in', self.category_ids.ids),
                ('product_id.categ_id.parent_id', 'in', self.category_ids.ids),
            ]

        if self.type == 'pending':
            transfer_line_domain += [('qty_pending', '>', 0)]
        elif self.type == 'delivered':
            transfer_line_domain += [('qty_done', '>', 0)]

        wms_transfer_line_ids = self.env['wms.transfer.line'].search(
            transfer_line_domain,
            order='transfer_id, id'
        )

        if not wms_transfer_line_ids:
            raise ValidationError("No se encontraron líneas de transferencia para los criterios seleccionados.")

        # =========================
        # PRECARGA DE RELACIONES
        # =========================
        # Esto fuerza prefetch y evita muchos accesos sueltos dentro del for.
        wms_transfer_line_ids.mapped('transfer_id.partner_id.parent_id')
        wms_transfer_line_ids.mapped('transfer_id.partner_address_id')
        wms_transfer_line_ids.mapped('transfer_id.sale_id')
        wms_transfer_line_ids.mapped('transfer_id.preselection_id')
        wms_transfer_line_ids.mapped('product_id.categ_id.parent_id')

        # =========================
        # PRECIOS Y DESCUENTOS
        # =========================
        price_map = self._get_price_map(wms_transfer_line_ids)

        # =========================
        # TAREAS EN UNA SOLA CONSULTA
        # =========================
        self.env.cr.execute("""
            SELECT
                wtl.transfer_line_id,
                string_agg(DISTINCT wt.name, ', ' ORDER BY wt.name) AS task_names
            FROM wms_task_line wtl
            JOIN wms_task wt ON wt.id = wtl.task_id
            WHERE wtl.transfer_line_id = ANY(%s)
            GROUP BY wtl.transfer_line_id
        """, [wms_transfer_line_ids.ids])
        task_names_by_line = dict(self.env.cr.fetchall())

        # =========================
        # LABELS DE SELECTION UNA SOLA VEZ
        # =========================
        line_state_selection = dict(self.env['wms.transfer.line']._fields['state']._description_selection(self.env))
        line_invoice_state_selection = dict(self.env['wms.transfer.line']._fields['invoice_state']._description_selection(self.env))
        line_availability_selection = dict(self.env['wms.transfer.line']._fields['availability']._description_selection(self.env))
        transfer_type_selection = dict(self.env['wms.transfer']._fields['operation_type']._description_selection(self.env))

        # =========================
        # ESCRITURA DEL EXCEL
        # =========================
        for line in wms_transfer_line_ids:
            wms_transfer = line.transfer_id
            product = line.product_id

            if not wms_transfer or not product:
                continue

            wms_transfer_date = (wms_transfer.create_date.strftime('%d/%m/%Y') if wms_transfer.create_date else '')
            partner = wms_transfer.partner_id
            if partner:
                parent_name = partner.parent_id.name or ""
                child_name = partner.name or ""
                if partner.company_type == "person" and parent_name:
                    partner_name = "%s / %s" % (parent_name, child_name)
                else:
                    partner_name = child_name

            else:
                partner_name = ""

            partner_address_name = (
                wms_transfer.partner_address_id.name
                if wms_transfer.partner_address_id
                else ""
            )

            categ = product.categ_id
            if categ:
                category_father_name = categ.parent_id.name if categ.parent_id else categ.name
            else:
                category_father_name = ""

            state = line_state_selection.get(line.state, line.state or '')
            state_invoice = line_invoice_state_selection.get(line.invoice_state, line.invoice_state or '')
            availability = line_availability_selection.get(line.availability, line.availability or '')
            type_transfer = transfer_type_selection.get(
                wms_transfer.operation_type,
                wms_transfer.operation_type or ''
            )

            if wms_transfer.sale_id:
                origen_name = wms_transfer.sale_id.name or ''
            elif wms_transfer.preselection_id:
                origen_name = wms_transfer.preselection_id.name or ''
            else:
                origen_name = ''

            task_names = task_names_by_line.get(line.id, '')

            date_llegada = line.incoming_eta.strftime('%d/%m/%Y') if line.incoming_eta else ''

            # VALORIZACION: el subtotal se calcula sobre la DEMANDA INICIAL de la línea.
            price_unit, discount = price_map.get(line.id, (0.0, 0.0))
            subtotal = self._get_subtotal(line.qty_demand, price_unit, discount)

            worksheet.write(row, 0, wms_transfer_date, fmt_text2)
            worksheet.write(row, 1, wms_transfer.name or '', fmt_text)
            worksheet.write(row, 2, type_transfer or '', fmt_text)
            worksheet.write(row, 3, partner_name, fmt_text)
            worksheet.write(row, 4, partner_address_name, fmt_text)
            worksheet.write(row, 5, wms_transfer.province_partner_address_id.name if wms_transfer.province_partner_address_id else '', fmt_text)
            worksheet.write(row, 6, origen_name, fmt_text2)
            worksheet.write(row, 7, product.default_code or '', fmt_text)
            worksheet.write(row, 8, product.name or '', fmt_text)
            worksheet.write(row, 9, category_father_name or '', fmt_text)

            worksheet.write_number(row, 10, line.bultos or 0.0, fmt_dec2)
            worksheet.write_number(row, 11, line.uxb or 0.0, fmt_int)
            worksheet.write_number(row, 12, line.qty_demand, fmt_int)
            worksheet.write_number(row, 13, price_unit or 0.0, fmt_money)
            worksheet.write_number(row, 14, discount or 0.0, fmt_percent)
            worksheet.write_number(row, 15, subtotal or 0.0, fmt_money)
            worksheet.write_number(row, 16, line.qty_pending or 0.0, fmt_int)
            worksheet.write_number(row, 17, line.qty_preparation or 0.0, fmt_int)
            worksheet.write_number(row, 18, line.qty_done or 0.0, fmt_int)
            worksheet.write_number(row, 19, line.qty_invoiced or 0.0, fmt_int)
            worksheet.write_number(row, 20, line.bultos_available or 0.0, fmt_dec2)
            worksheet.write_number(row, 21, line.available_percent or 0.0, fmt_dec2)
            worksheet.write(row, 22, task_names or '', fmt_text)
            worksheet.write(row, 23, state or '', fmt_text)
            worksheet.write(row, 24, state_invoice or '', fmt_text)
            worksheet.write(row, 25, availability or '', fmt_text)
            worksheet.write_number(row, 26, line.incoming_qty or 0.0, fmt_int)
            worksheet.write_number(row, 27, line.incoming_bultos or 0.0, fmt_dec2)
            worksheet.write(row, 28, date_llegada or '', fmt_text)
            worksheet.write(row, 29, line.incoming_license or '', fmt_text)
            row += 1
        workbook.close()
        output.seek(0)

        archivo_excel   = base64.b64encode(output.read())
        partner_names   = "_".join(self.partner_ids.mapped('name')) if self.partner_ids else "todos"
        attachment = self.env['ir.attachment'].create({
            'name': f'Transferencias Valorizadas {partner_names.lower()} - {fields.Date.today()}.xlsx',
            'type': 'binary',
            'datas': archivo_excel,
            'mimetype': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        })

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Éxito',
                'message': 'Excel generado correctamente.',
                'type': 'success',
                'sticky': False,
                'next': {
                    'type': 'ir.actions.act_url',
                    'url': f'/web/content/{attachment.id}?download=true',
                    'target': 'self',
                }
            }
        }


    def _generar_reporte_resumido_por_transferencia(self):
        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output, {'constant_memory': True})
        worksheet = workbook.add_worksheet('Valorizado Resumido')

        # =========================
        # FORMATOS
        # =========================
        fmt_title = workbook.add_format({
            'bold': True,
            'font_color': '#FFFFFF',
            'bg_color': '#000000',
            'align': 'center',
            'valign': 'vcenter',
            'border': 1,
            'border_color': '#FFFFFF',
        })

        fmt_header = workbook.add_format({
            'bold': True,
            'font_color': '#FFFFFF',
            'bg_color': '#000000',
            'align': 'center',
            'valign': 'vcenter',
            'border': 1,
            'border_color': '#FFFFFF',
        })
        fmt_text = workbook.add_format({'border': 1, 'align': 'left', 'valign': 'vcenter'})
        fmt_text2 = workbook.add_format({'border': 1, 'align': 'center', 'valign': 'vcenter'})
        fmt_int = workbook.add_format({'border': 1, 'align': 'center', 'valign': 'vcenter', 'num_format': '0'})
        fmt_dec2 = workbook.add_format({'border': 1, 'align': 'center', 'valign': 'vcenter', 'num_format': '0.00'})
        fmt_money = workbook.add_format({'border': 1, 'align': 'right', 'valign': 'vcenter', 'num_format': '$#,##0.00'})
        fmt_percent = workbook.add_format({'border': 1, 'align': 'center', 'valign': 'vcenter', 'num_format': '0.00'})

        # =========================
        # ENCABEZADOS
        # =========================
        # Columnas comunes a los tres tipos de reporte.
        headers = [
            'FECHA',
            'CLIENTE',
            'PEDIDO VENTA',
            'CODIGO',
            'PRODUCTO',
            'UxB',
            'DEMANDA INICIAL',
            'MONTO UNITARIO',
            'DESCUENTO %',
            'SUBTOTAL',
        ]

        if self.type == 'pending':
            headers += ['BULTOS PENDIENTES', 'UNIDADES PENDIENTES']
        elif self.type == 'delivered':
            headers += ['BULTOS ENTREGADOS', 'UNIDADES ENTREGADAS']
        else:
            headers += ['BULTOS PENDIENTES', 'UNIDADES PENDIENTES', 'BULTOS ENTREGADOS', 'UNIDADES ENTREGADAS']

        headers += [
            'CATEGORÍA DE PRODUCTO',
            'TRANSFERENCIA',
            'TAREAS',
            'ESTADO',
            'COMPAÑÍA',
        ]

        # =========================
        # COLUMNAS
        # =========================
        worksheet.set_column(0, 0, 15)   # FECHA
        worksheet.set_column(1, 1, 40)   # CLIENTE
        worksheet.set_column(2, 2, 20)   # PEDIDO VENTA
        worksheet.set_column(3, 3, 10)   # CODIGO
        worksheet.set_column(4, 4, 70)   # PRODUCTO
        worksheet.set_column(5, 5, 10)   # UxB
        worksheet.set_column(6, 6, 15)   # DEMANDA INICIAL
        worksheet.set_column(7, 7, 18)   # MONTO UNITARIO
        worksheet.set_column(8, 8, 13)   # DESCUENTO %
        worksheet.set_column(9, 9, 20)   # SUBTOTAL
        worksheet.set_column(10, len(headers) - 6, 18)                 # BULTOS / UNIDADES
        worksheet.set_column(len(headers) - 5, len(headers) - 5, 30)   # CATEGORÍA DE PRODUCTO
        worksheet.set_column(len(headers) - 4, len(headers) - 4, 20)   # TRANSFERENCIA
        worksheet.set_column(len(headers) - 3, len(headers) - 3, 30)   # TAREAS
        worksheet.set_column(len(headers) - 2, len(headers) - 2, 15)   # ESTADO
        worksheet.set_column(len(headers) - 1, len(headers) - 1, 25)   # COMPAÑÍA
        # Alto de filas de título/encabezado
        worksheet.set_row(0, 20)
        worksheet.set_row(1, 18)

        # =========================
        # TITULO
        # =========================
        cantidad_col = len(headers) - 1
        if self.partner_ids:
            nombres_clientes = self.partner_ids.mapped('name')
            if len(nombres_clientes) <= 3:
                titulo_cliente = ', '.join(nombres_clientes)
            else:
                titulo_cliente = ', '.join(nombres_clientes[:3]) + ' +%s más' % (len(nombres_clientes) - 3)
        else:
            titulo_cliente = 'TODOS LOS CLIENTES'

        worksheet.merge_range(0, 0, 0, cantidad_col, titulo_cliente.upper(), fmt_title)

        for col, h in enumerate(headers):
            worksheet.write(1, col, h, fmt_header)

        # =========================
        # DOMAIN
        # =========================
        domain = [('state', '!=', 'cancel')]
        if self.temporada == 't_nino_2026':
            domain += [('create_date', '>=', date(2026, 3, 1)), ('create_date', '<=', date(2026, 8, 31))]
        elif self.temporada == 't_nav_2026':
            domain += [('create_date', '>=', date(2026, 9, 1)), ('create_date', '<=', date(2027, 2, 28))]

        client_ids = []
        client_address_ids = []
        if self.partner_ids:
            client_ids += self.partner_ids.ids
        if self.parent_ids:
            client_address_ids += self.parent_ids.ids
        if client_ids:
            domain += [('partner_id', 'in', client_ids)]
        if client_address_ids:
            domain += [('partner_address_id', 'in', client_address_ids)]

        wms_task_ids = self.env['wms.transfer'].search(domain)
        if not wms_task_ids:
            raise ValidationError("No se encontraron transferencias para los criterios seleccionados.")

        # =========================
        # DATA OPTIMIZADA
        # =========================
        row = 2

        # Buscar todas las líneas de transferencia de una vez
        transfer_line_domain = [('transfer_id', 'in', wms_task_ids.ids), ('product_id', '!=', False)]
        if self.category_ids:
            transfer_line_domain += [
                '|',
                ('product_id.categ_id', 'in', self.category_ids.ids),
                ('product_id.categ_id.parent_id', 'in', self.category_ids.ids),
            ]

        wms_transfer_lines = self.env['wms.transfer.line'].search(transfer_line_domain, order='transfer_id, id')
        if not wms_transfer_lines:
            raise ValidationError("No se encontraron líneas de transferencia para los criterios seleccionados.")

        # Buscar todas las líneas de tarea de una vez
        task_line_domain = [('transfer_line_id', 'in', wms_transfer_lines.ids), ('task_id.state_preparation', 'not in', ['cancel', 'undone'])]
        if self.type == 'delivered':
            task_line_domain += [('task_id.digip_state', 'in', ['received', 'remitido', 'completed'])]
        elif self.type == 'pending':
            task_line_domain += [('task_id.digip_state', 'in', ['no', 'sent', 'pending', 'preparation'])]

        task_lines = self.env['wms.task.line'].search(task_line_domain)
        # Agrupar tareas por línea de transferencia
        task_line_map = defaultdict(lambda: {
            'quantity': 0.0,
            'quantity_picked': 0.0,
            'task_names': set(),
        })

        for task_line in task_lines:
            transfer_line_id                                    = task_line.transfer_line_id.id
            task_line_map[transfer_line_id]['quantity']         += task_line.quantity or 0.0
            task_line_map[transfer_line_id]['quantity_picked']  += task_line.quantity_picked or 0.0
            if task_line.task_id and task_line.task_id.name:
                task_line_map[transfer_line_id]['task_names'].add(task_line.task_id.name)

        # Precargar UxB por producto
        products        = wms_transfer_lines.mapped('product_id')
        uxb_map         = {}
        categoria_map   = {}

        for product in products:
            uxb_map[product.id] = product.packaging_ids[:1].qty if product.packaging_ids else 0.0
            if product.categ_id:
                if product.categ_id.parent_id:
                    categoria_map[product.id] = product.categ_id.parent_id.name
                else:
                    categoria_map[product.id] = product.categ_id.name
            else:
                categoria_map[product.id] = ''

        # Precios y descuentos por línea de transferencia
        price_map = self._get_price_map(wms_transfer_lines)

        # Recorrer directamente líneas de transferencia
        for transfer_line in wms_transfer_lines:

            wms_transfer    = transfer_line.transfer_id
            product         = transfer_line.product_id
            if not wms_transfer or not product:
                continue

            wms_transfer_date   = wms_transfer.create_date.strftime('%d/%m/%Y') if wms_transfer.create_date else ''
            partner             = wms_transfer.partner_id
            if partner:
                parent_name = partner.parent_id.name or ""
                child_name = partner.name or ""
                if partner.company_type == "person" and parent_name:
                    partner_name = f"{parent_name} / {child_name}"
                else:
                    partner_name = child_name
            else:
                partner_name = ""

            task_data = task_line_map.get(transfer_line.id)
            if task_data:
                unidades_entregadas = task_data['quantity_picked']
                unidades_pendientes = task_data['quantity'] - unidades_entregadas
                tareas_names        = ", ".join(sorted(task_data['task_names']))
            else:
                unidades_entregadas = 0.0
                unidades_pendientes = transfer_line.qty_demand
                tareas_names = ''

            # Filtros finales según tipo de reporte
            if self.type == 'delivered' and unidades_entregadas == 0.0:
                continue

            if self.type == 'pending' and unidades_pendientes == 0.0:
                continue

            estado = 'PENDIENTE'
            if unidades_pendientes > 0 and unidades_entregadas > 0:
                estado = 'PARCIAL'
            elif unidades_entregadas > 0 and unidades_pendientes == 0:
                estado = 'ENTREGADO'

            uxb                 = uxb_map.get(product.id, 0.0)
            bultos_pendientes   = unidades_pendientes / uxb if uxb else 0.0
            bultos_entregados   = unidades_entregadas / uxb if uxb else 0.0
            categoria           = categoria_map.get(product.id, '')

            # VALORIZACION: el subtotal se calcula sobre la DEMANDA INICIAL de la línea.
            price_unit, discount = price_map.get(transfer_line.id, (0.0, 0.0))
            subtotal = self._get_subtotal(transfer_line.qty_demand, price_unit, discount)

            worksheet.write(row, 0, wms_transfer_date, fmt_text2)
            worksheet.write(row, 1, partner_name, fmt_text)
            worksheet.write(row, 2, wms_transfer.sale_id.name if wms_transfer.sale_id else '', fmt_text2)
            worksheet.write(row, 3, product.default_code or '', fmt_text2)
            worksheet.write(row, 4, product.name or '', fmt_text)
            worksheet.write_number(row, 5, uxb, fmt_int)
            worksheet.write_number(row, 6, transfer_line.qty_demand, fmt_int)
            worksheet.write_number(row, 7, price_unit or 0.0, fmt_money)
            worksheet.write_number(row, 8, discount or 0.0, fmt_percent)
            worksheet.write_number(row, 9, subtotal or 0.0, fmt_money)

            if self.type == 'pending':
                worksheet.write_number(row, 10, bultos_pendientes, fmt_dec2)
                worksheet.write_number(row, 11, unidades_pendientes, fmt_int)
                col = 12

            elif self.type == 'delivered':
                worksheet.write_number(row, 10, bultos_entregados, fmt_dec2)
                worksheet.write_number(row, 11, unidades_entregadas, fmt_int)
                col = 12

            else:
                worksheet.write_number(row, 10, bultos_pendientes, fmt_dec2)
                worksheet.write_number(row, 11, unidades_pendientes, fmt_int)
                worksheet.write_number(row, 12, bultos_entregados, fmt_dec2)
                worksheet.write_number(row, 13, unidades_entregadas, fmt_int)
                col = 14

            worksheet.write(row, col, categoria, fmt_text)
            worksheet.write(row, col + 1, wms_transfer.name or '', fmt_text)
            worksheet.write(row, col + 2, tareas_names, fmt_text)
            worksheet.write(row, col + 3, estado, fmt_text2)
            worksheet.write(row, col + 4, wms_transfer.company_id.name or '', fmt_text2)
            row += 1
        workbook.close()
        output.seek(0)

        archivo_excel   = base64.b64encode(output.read())
        partner_names   = "_".join(self.partner_ids.mapped('name')) if self.partner_ids else "todos"
        attachment      = self.env['ir.attachment'].create({
            'name': f'Valorizado {partner_names.lower()} - {fields.Date.today()}.xlsx',
            'type': 'binary',
            'datas': archivo_excel,
            'store_fname': f'Valorizado {partner_names.lower()} - {fields.Date.today()}.xlsx',
            'mimetype': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        })

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Éxito',
                'message': 'Excel generado correctamente.',
                'type': 'success',
                'sticky': False,
                'next': {
                    'type': 'ir.actions.act_url',
                    'url': f'/web/content/{attachment.id}?download=true',
                    'target': 'self',
                }
            }
        }
