from odoo import models, fields, api
from collections import defaultdict
from odoo.exceptions import ValidationError
from odoo.tools import float_round
from datetime import date
import base64
import io
import xlsxwriter, logging
from . import excel
_logger = logging.getLogger(__name__)


class ReportWmsTaskWizard(models.TransientModel):
    _name = 'report.wms.task.wizard'
    _description = 'Reporte de Tareas'

    temporada = fields.Selection(string='Temporada', selection=[
        ('t_nino_2026', 'Temporada Niño 2026'),
        ('t_nav_2026', 'Temporada Navidad 2026'),
    ], required=True, default='t_nino_2026', help='Seleccionar la temporada para el reporte')  
    partner_ids = fields.Many2many(
        'res.partner',
        'report_wms_task_wizard_partner_rel',
        'wizard_id',
        'partner_id',
        string='Clientes',
        domain=[('is_company', '=', True)],
        help='Seleccionar uno o varios clientes. Si se deja vacío, trae todos.'
    )
    parent_ids = fields.Many2many('res.partner', string='Cliente Relacionado', help='Filtrar por empresa padre y los que pertenecen a ella',
                                domain=[('company_type', '=', 'person'), ('parent_id', '!=', False)])
    category_ids = fields.Many2many('product.category', string='Categorías de Producto', help='Filtrar por categorías de producto', domain=[('parent_id', '=', False)])
    type = fields.Selection(string='Tipo de Reporte', selection=[
        ('pending', 'Pendientes de Envío'),
        ('delivered', 'Entregadas'),
        ('all', 'Todas'),
    ], required=True, default='pending', help='Seleccionar el tipo de reporte')
    option = fields.Selection(string='Opción', selection=[
        ('forline', 'Reporte por Línea de Tarea'),
        ('fortask', 'Reporte Resumido por Tarea'),
    ], required=True, default='forline', help='Seleccionar la opción de reporte')

    @api.onchange('partner_ids')
    def _onchange_partner_ids(self):
        self.parent_ids = [(5, 0, 0)]

        domain_parent_ids = [
            ('company_type', '=', 'person'),
            ('parent_id', '!=', False),
        ]

        if self.partner_ids:
            domain_parent_ids = [
                ('company_type', '=', 'person'),
                ('parent_id', 'in', self.partner_ids.ids),
            ]

            parent_ids = self.env['res.partner'].search(domain_parent_ids)
            self.parent_ids = [(6, 0, parent_ids.ids)]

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
        
    def action_generar_excel(self):
        if self.option == 'forline':
            data = self._generar_reporte_por_linea()
        else:
            data = self._generar_reporte_resumido_por_tarea()
        
        return data

    def _generar_reporte_por_linea(self):
        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output, {'constant_memory': True})
        if self.option == 'forline':
            worksheet = workbook.add_worksheet('Tareas por Línea')
        else:
            worksheet = workbook.add_worksheet('Tareas')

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
        # =========================
        # COLUMNAS
        # =========================
        worksheet.set_column(0, 0, 15)  # FECHA
        worksheet.set_column(1, 1, 15)  # Nro TAREAS
        worksheet.set_column(2, 2, 15)  # TIPO        
        worksheet.set_column(3, 3, 40)  # CLIENTE
        worksheet.set_column(4, 4, 40)  # DIRECCION DE ENTREGA
        worksheet.set_column(5, 5, 20)  # TRANSFERENCIA
        worksheet.set_column(6, 6, 60)  # PRODUCTO
        worksheet.set_column(7, 7, 30)  # CATEGORIAS PRODUCTO
        worksheet.set_column(8, 8, 30)  # DEMANDA
        worksheet.set_column(9, 9, 30)  # CANTIDAD PICKEADA
        worksheet.set_column(10, 10, 30)  # CANTIDAD CONTROLADA
        worksheet.set_column(11, 11, 30)  # TIPO
        worksheet.set_column(12, 12, 30)  # DIGIP
        worksheet.set_column(13, 13, 30)  # ESTADO FACTURA
        worksheet.set_column(14, 14, 30)  # ESTADO
        worksheet.set_row(0, 20)
        worksheet.set_row(1, 18)

        # =========================
        # TITULO
        # =========================
        cantidad_col = 15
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
        worksheet.set_column(1, 1, 13)  # Nro TAREAS
        worksheet.set_column(2, 2, 15)  # TIPO        
        worksheet.set_column(3, 3, 40)  # CLIENTE
        worksheet.set_column(4, 4, 40)  # DIRECCION DE ENTREGA
        worksheet.set_column(5, 5, 20)  # PEDIDO VENTA/PRESELECCIÓN
        worksheet.set_column(6, 6, 15)  # TRANSFERENCIA
        worksheet.set_column(7, 7, 10)  # CODIGO DE PRODUCTO
        worksheet.set_column(8, 8, 60)  # PRODUCTO
        worksheet.set_column(9, 9, 40)  # CATEGORIAS PRODUCTO
        worksheet.set_column(10, 10, 15)  # DEMANDA
        worksheet.set_column(11, 11, 15)  # CANTIDAD PICKEADA
        worksheet.set_column(12, 12, 15)  # CANTIDAD CONTROLADA
        worksheet.set_column(13, 13, 20)  # DIGIP
        worksheet.set_column(14, 14, 20)  # ESTADO FACTURA
        worksheet.set_column(15, 15, 20)  # ESTADO
        
        headers = [
            'FECHA',
            'Nro TAREA', 
            'TIPO',
            'CLIENTE', 
            'DIRECCIÓN DE ENTREGA', 
            'TRANSFERENCIA',
            'PEDIDO VENTA/PRESELECCIÓN',
            'CODIGO',
            'PRODUCTO',
            'CATEGORIAS PRODUCTO',
            'DEMANDA',
            'CANTIDAD PICKEADA',
            'CANTIDAD CONTROLADA',
            'DIGIP',
            'ESTADO DE FACTURA',
            'ESTADO'
        ]
        for col, h in enumerate(headers):
            worksheet.write(1, col, h, fmt_header)

        # =========================
        # DOMAIN
        # =========================
        domain = [('state_preparation', '!=', 'cancel')]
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
        if self.type == 'pending':
            domain += [('digip_state', 'in', ['no', 'sent', 'pending', 'preparation'])]
        elif self.type == 'delivered':
            domain += [('digip_state', 'in', ['received', 'remitido', 'completed'])]
        

        wms_task_ids = self.env['wms.task'].search(domain)
        if not wms_task_ids:
            raise ValidationError("No se encontraron tareas para los criterios seleccionados.")

        # =========================
        # DATA OPTIMIZADA
        # =========================
        row = 2

        # Buscar todas las líneas de transferencia de una vez
        task_line_domain = [('task_id', 'in', wms_task_ids.ids), ('product_id', '!=', False)]
        if self.category_ids:
            task_line_domain += [
                '|',
                ('product_id.categ_id', 'in', self.category_ids.ids),
                ('product_id.categ_id.parent_id', 'in', self.category_ids.ids),
            ]

        wms_task_line_ids = self.env['wms.task.line'].search(task_line_domain, order='task_id, id')
        if not wms_task_line_ids:
            raise ValidationError("No se encontraron líneas de tarea para los criterios seleccionados.")
 
        # Recorrer directamente líneas de transferencia
        for line in wms_task_line_ids:
            wms_transfer    = line.task_id.transfer_id
            product         = line.product_id
            if not wms_transfer or not product:
                continue

            wms_task_date   = line.task_id.create_date.strftime('%d/%m/%Y') if line.task_id.create_date else ''
            partner         = line.task_id.partner_id
            if partner:
                parent_name = partner.parent_id.name or ""
                child_name = partner.name or ""
                if partner.company_type == "person" and parent_name:
                    partner_name = f"{parent_name} / {child_name}"
                else:
                    partner_name = child_name
            else:
                partner_name = ""
                
            partner_address_name = ""
            if line.task_id.partner_address_id:
                partner_address_name = line.task_id.partner_address_id.name or ""
                
            task = line.task_id
            category_father_name = product.categ_id.parent_id.name if product.categ_id and product.categ_id.parent_id else ''
            state_digip = self._get_selection_label(task, 'digip_state')
            state_invoice = self._get_selection_label(task, 'invoice_state')
            state_preparation = self._get_selection_label(task, 'state_preparation')
            type_task = self._get_selection_label(task, 'type')
            
            worksheet.write(row, 0, wms_task_date, fmt_text2)
            worksheet.write(row, 1, line.task_id.name or '', fmt_text)
            worksheet.write(row, 2, type_task or '', fmt_text)
            worksheet.write(row, 3, partner_name, fmt_text)
            worksheet.write(row, 4, partner_address_name, fmt_text)
            worksheet.write(row, 5, wms_transfer.name or '', fmt_text2)
            worksheet.write(row, 6, wms_transfer.sale_id.name if wms_transfer.sale_id else wms_transfer.preselection_id.name if wms_transfer.preselection_id else '', fmt_text2)
            worksheet.write(row, 7, product.default_code or '', fmt_text)
            worksheet.write(row, 8, product.name or '', fmt_text)
            worksheet.write(row, 9, category_father_name or '', fmt_text)
            worksheet.write_number(row, 10, line.quantity, fmt_int)
            worksheet.write_number(row, 11, line.quantity_picked or 0.0, fmt_int)
            worksheet.write_number(row, 12, line.quantity_controlled or 0.0, fmt_int)
            worksheet.write(row, 13, state_digip or '', fmt_text)
            worksheet.write(row, 14, state_invoice or '', fmt_text)
            worksheet.write(row, 15, state_preparation or '', fmt_text)
            row += 1
        workbook.close()
        output.seek(0)

        archivo_excel   = base64.b64encode(output.read())
        partner_names   = "_".join(self.partner_ids.mapped('name')) if self.partner_ids else "todos"
        attachment      = self.env['ir.attachment'].create({
            'name': f'Tareas {partner_names.lower()} - {fields.Date.today()}.xlsx',
            'type': 'binary',
            'datas': archivo_excel,
            'store_fname': f'Tareas {partner_names.lower()} - {fields.Date.today()}.xlsx',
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


    def _generar_reporte_resumido_por_tarea(self):
        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output, {'constant_memory': True})
        if self.option == 'forline':
            worksheet = workbook.add_worksheet('Tareas por Línea')
        else:
            worksheet = workbook.add_worksheet('Tareas')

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
        # =========================
        # COLUMNAS
        # =========================
        if self.option == 'fortask':
            worksheet.set_column(0, 0, 15)  # FECHA
            worksheet.set_column(1, 1, 15)  # Nro TAREAS
            worksheet.set_column(2, 2, 40)  # CLIENTE
            worksheet.set_column(3, 3, 30)  # DIRECCIÓN DE ENTREGA
            worksheet.set_column(4, 4, 30)  # ETIQUETA
            worksheet.set_column(5, 5, 30)  # TRANSFERENCIA
            worksheet.set_column(6, 6, 30)  # PEDIDO VENTA
            worksheet.set_column(7, 7, 30)  # CATEGORIAS PRODUCTO
            worksheet.set_column(8, 8, 30)  # BULTOS
            worksheet.set_column(9, 9, 30)  # BULTOS PREPARADOS
            worksheet.set_column(10, 10, 15)  # COMPLETADO %
            worksheet.set_column(11, 11, 15)  # TIPO
            worksheet.set_column(12, 12, 80)  # DIGIP
            worksheet.set_column(13, 13, 10)  # ESTADO
        else:
            worksheet.set_column(0, 0, 15)  # FECHA
            worksheet.set_column(1, 1, 15)  # Nro TAREAS
            worksheet.set_column(2, 2, 40)  # CLIENTE
            worksheet.set_column(3, 3, 30)  # DIRECCIÓN DE ENTREGA
            worksheet.set_column(4, 4, 30)  # ETIQUETA
            worksheet.set_column(5, 5, 30)  # TRANSFERENCIA
            worksheet.set_column(6, 6, 30)  # PEDIDO VENTA
            worksheet.set_column(7, 7, 30)  # CATEGORIAS PRODUCTO
            worksheet.set_column(8, 8, 30)  # BULTOS
            worksheet.set_column(9, 9, 30)  # BULTOS PREPARADOS
            worksheet.set_column(10, 10, 15)  # COMPLETADO %
            worksheet.set_column(11, 11, 15)  # TIPO
            worksheet.set_column(12, 12, 80)  # DIGIP
            worksheet.set_column(13, 13, 10)  # ESTADO
        # Alto de filas de título/encabezado
        worksheet.set_row(0, 20)
        worksheet.set_row(1, 18)

        # =========================
        # TITULO
        # =========================
        cantidad_col = 13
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
        if self.type == 'pending':
            headers = [
                'FECHA',
                'Nro TAREA', 
                'CLIENTE', 
                'DIRECCIÓN DE ENTREGA', 
                'ETIQUETA',
                'TRANSFERENCIA',
                'PEDIDO VENTA',
                'CATEGORIAS PRODUCTO',
                'BULTOS',
                'BULTOS PREPARADOS',
                'COMPLETADO %',
                'TIPO',
                'DIGIP',
                'ESTADO'
            ]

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
        task_line_domain = [('transfer_line_id', 'in', wms_transfer_lines.ids), ('task_id.state_preparation', '!=', 'cancel')]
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
                unidades_pendientes = transfer_line.qty_demand or 0.0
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

            worksheet.write(row, 0, wms_transfer_date, fmt_text2)
            worksheet.write(row, 1, partner_name, fmt_text)
            worksheet.write(row, 2, wms_transfer.sale_id.name if wms_transfer.sale_id else '', fmt_text2)
            worksheet.write(row, 3, product.default_code or '', fmt_text2)
            worksheet.write(row, 4, product.name or '', fmt_text)
            worksheet.write_number(row, 5, uxb, fmt_int)
            worksheet.write_number(row, 6, transfer_line.qty_demand or 0.0, fmt_dec2)

            if self.type == 'pending':
                worksheet.write_number(row, 7, bultos_pendientes, fmt_dec2)
                worksheet.write_number(row, 8, unidades_pendientes, fmt_int)
                worksheet.write(row, 9, categoria, fmt_text)
                worksheet.write(row, 10, wms_transfer.name or '', fmt_text)
                worksheet.write(row, 11, tareas_names, fmt_text)
                worksheet.write(row, 12, estado, fmt_text2)
                worksheet.write(row, 13, wms_transfer.company_id.name or '', fmt_text2)

            elif self.type == 'delivered':
                worksheet.write_number(row, 7, bultos_entregados, fmt_dec2)
                worksheet.write_number(row, 8, unidades_entregadas, fmt_int)
                worksheet.write(row, 9, categoria, fmt_text)
                worksheet.write(row, 10, wms_transfer.name or '', fmt_text)
                worksheet.write(row, 11, tareas_names, fmt_text)
                worksheet.write(row, 12, estado, fmt_text2)
                worksheet.write(row, 13, wms_transfer.company_id.name or '', fmt_text2)

            else:
                worksheet.write_number(row, 7, bultos_pendientes, fmt_dec2)
                worksheet.write_number(row, 8, unidades_pendientes, fmt_int)
                worksheet.write_number(row, 9, bultos_entregados, fmt_dec2)
                worksheet.write_number(row, 10, unidades_entregadas, fmt_int)
                worksheet.write(row, 11, categoria, fmt_text)
                worksheet.write(row, 12, wms_transfer.name or '', fmt_text)
                worksheet.write(row, 13, tareas_names, fmt_text)
                worksheet.write(row, 14, estado, fmt_text2)
                worksheet.write(row, 15, wms_transfer.company_id.name or '', fmt_text2)
            row += 1
        workbook.close()
        output.seek(0)

        archivo_excel   = base64.b64encode(output.read())
        partner_names   = "_".join(self.partner_ids.mapped('name')) if self.partner_ids else "todos"
        attachment      = self.env['ir.attachment'].create({
            'name': f'Pendientes {partner_names.lower()} - {fields.Date.today()}.xlsx',
            'type': 'binary',
            'datas': archivo_excel,
            'store_fname': f'Pendientes {partner_names.lower()} - {fields.Date.today()}.xlsx',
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