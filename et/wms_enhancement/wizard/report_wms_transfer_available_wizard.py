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


class ReportWmsTransferAvailableWizard(models.TransientModel):
    _name = 'report.wms.transfer.available.wizard'
    _description = 'Reporte de Transferencias Disponibles para Envío'

    temporada = fields.Selection(string='Temporada', selection=[
        ('t_nino_2026', 'Temporada Niño 2026'),
        ('t_nav_2026', 'Temporada Navidad 2026'),
    ], required=True, default='t_nino_2026', help='Seleccionar la temporada para el reporte')  
    partner_ids = fields.Many2many(
        'res.partner',
        'report_wms_transfer_available_wizard_partner_rel',
        'wizard_id',
        'partner_id',
        string='Clientes',
        domain=[('is_company', '=', True)],
        help='Seleccionar uno o varios clientes. Si se deja vacío, trae todos.'
    )
    parent_ids = fields.Many2many('res.partner', string='Cliente Relacionado', help='Filtrar por empresa padre y los que pertenecen a ella',
                                domain=[('company_type', '=', 'person'), ('parent_id', '!=', False)])
    category_ids = fields.Many2many('product.category', string='Categorías de Producto', help='Filtrar por categorías de producto', domain=[('parent_id', '=', False)])
    type_partner = fields.Selection(string='Tipo de Cliente', selection=[
        ('all', 'Todos'),
        ('general', 'General'),
        ('gc', 'Grandes Cadenas'),
        ('marketing', 'Marketing'),
    ], required=True, default='general', help='Seleccionar el tipo de cliente para el reporte')
    province_partner_address_ids = fields.Many2many('res.country.state', string='Provincias de Dirección de Entrega', 
                                                    domain=[('country_id.code', '=', 'AR')], help='Filtrar por provincias de las direcciones de entrega')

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

            #parent_ids = self.env['res.partner'].search(domain_parent_ids)
            #self.parent_ids = [(6, 0, parent_ids.ids)]
        return {
            'domain': {
                'parent_ids': domain_parent_ids
            }
        }
        
    def action_generar_excel(self):
        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output, {'constant_memory': True})
        worksheet = workbook.add_worksheet('Inventario')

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
        fmt_porcent = workbook.add_format({'border': 1, 'align': 'center', 'valign': 'vcenter', 'num_format': '0%'})

        # =========================
        # COLUMNAS
        # =========================
        worksheet.set_column(0, 0, 15)  # FECHA
        worksheet.set_column(1, 1, 40)  # CLIENTE
        worksheet.set_column(2, 2, 30)  # DIRECCIÓN DE ENTREGA
        worksheet.set_column(3, 3, 25)  # PROVINCIA
        worksheet.set_column(4, 4, 15)  # PEDIDO VENTA
        worksheet.set_column(5, 5, 15)  # CODIGO
        worksheet.set_column(6, 6, 80)  # DESCRIPCION
        worksheet.set_column(7, 7, 20)  # BULTOS DEMANDADOS
        worksheet.set_column(8, 8, 20)  # BULTOS PENDIENTES
        worksheet.set_column(9, 9, 10)  # UxB
        worksheet.set_column(10, 10, 20)  # DEMANDA INICIAL
        worksheet.set_column(11, 11, 20)  # DEMANDA PENDIENTE
        worksheet.set_column(12, 12, 20)  # BULTOS DISPONIBLES
        worksheet.set_column(13, 13, 20)  # DISPONIBLE PREPARACION
        worksheet.set_column(14, 14, 20)  # RUBRO
        worksheet.set_column(15, 15, 20)  # Nro TRANSFERENCIA
        worksheet.set_column(16, 16, 20)  # ESTADO
        worksheet.set_column(17, 17, 20)  # COMPAÑIA
        

        # Alto de filas de título/encabezado
        worksheet.set_row(0, 20)
        worksheet.set_row(1, 18)

        # =========================
        # TITULO
        # =========================
        cantidad_col = 17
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
        headers = ['FECHA', 
                'CLIENTE',
                'DIRECCIÓN DE ENTREGA', 
                'PROVINCIA',
                'Nro PEDIDO', 
                'CODIGO', 
                'DESCRIPCION',
                'BULTOS DEMANDADOS',
                'BULTOS PENDIENTES', 
                'UxB', 
                'DEMANDA INICIAL',
                'DEMANDA PENDIENTE'
                'BULTOS DISPONIBLES', 
                'DISPONIBLE PREPARACION', 
                'RUBRO', 
                'Nro TRANSFERENCIA', 
                'ESTADO',  
                'COMPAÑIA']
        for col, h in enumerate(headers):
            worksheet.write(1, col, h, fmt_header)

        # =========================
        # DOMAIN
        # =========================
        domain = [('state', '!=', 'cancel'), ('operation_type', '=', 'outgoing')]
        
        clientes_ids = []
        direccion_entrega_ids = []
        provincias_ids = []
        if self.temporada == 't_nino_2026':
            domain += [('create_date', '>=', date(2026, 3, 1)), ('create_date', '<=', date(2026, 8, 31))]
        elif self.temporada == 't_nav_2026':
            domain += [('create_date', '>=', date(2026, 9, 1)), ('create_date', '<=', date(2027, 2, 28))]

        if self.parent_ids:
            direccion_entrega_ids += self.parent_ids.ids
        if self.partner_ids:
            clientes_ids += self.partner_ids.ids
        if self.parent_ids:
            clientes_ids += self.parent_ids.ids
        if clientes_ids:
            domain += [('partner_id', 'in', clientes_ids)]
        if direccion_entrega_ids:
            domain += [('partner_address_id', 'in', direccion_entrega_ids)]
        if self.province_partner_address_ids:
            provincias_ids += self.province_partner_address_ids.ids
            domain += [('province_partner_address_id', 'in', provincias_ids)]
            
            
        tag_gc = self.env['res.partner.category'].search([
            ('name', '=', 'GC')
        ], limit=1)

        tag_marketing = self.env['res.partner.category'].search([
            ('name', '=', 'Marketing')
        ], limit=1)

        gc_marketing_tag_ids = (tag_gc | tag_marketing).ids
        if self.type_partner:
            if self.type_partner == 'general':
                domain += [('partner_tag_ids', 'not in', gc_marketing_tag_ids)]

            elif self.type_partner == 'gc':
                if tag_gc:
                    domain += [('partner_tag_ids', 'in', tag_gc.ids)]
                else:
                    domain += [('id', '=', False)]

            elif self.type_partner == 'marketing':
                if tag_marketing:
                    domain += [('partner_tag_ids', 'in', tag_marketing.ids)]
                else:
                    domain += [('id', '=', False)]

        wms_transfers = self.env['wms.transfer'].search(domain)
        if not wms_transfers:
            raise ValidationError("No se encontraron transferencias para los criterios seleccionados.")

        # =========================
        # DATA OPTIMIZADA
        # =========================
        row = 2

        # Buscar todas las líneas de transferencia de una vez
        transfer_line_domain = [('is_available', '=', True), ('transfer_id', 'in', wms_transfers.ids), ('product_id', '!=', False), ('available_percent', '=', 100)]
        if self.category_ids:
            transfer_line_domain += [
                '|',
                ('product_id.categ_id', 'in', self.category_ids.ids),
                ('product_id.categ_id.parent_id', 'in', self.category_ids.ids),
            ]

        wms_transfer_lines = self.env['wms.transfer.line'].search(transfer_line_domain, order='transfer_id, id')
        if not wms_transfer_lines:
            raise ValidationError("No se encontraron líneas de transferencia para los criterios seleccionados.")
        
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
                
            partner_address     = wms_transfer.partner_address_id
            if partner_address:
                partner_address_name = f"{partner_address.name or ''}"

            unidades_pendientes = transfer_line.qty_pending
            unidades_demandadas = transfer_line.qty_demand
            unidades_entregadas = transfer_line.qty_preparation or transfer_line.qty_done
            
            estado = 'PENDIENTE'
            if unidades_pendientes > 0 and unidades_entregadas > 0:
                estado = 'PARCIAL'
            elif unidades_entregadas > 0 and unidades_pendientes == 0:
                estado = 'ENTREGADO'

            uxb                 = uxb_map.get(product.id, 0.0)
            categoria           = categoria_map.get(product.id, '')
            
            bultos_pendientes = float_round(unidades_pendientes / uxb, 2) if uxb else 0.0
            worksheet.write(row, 0, wms_transfer_date, fmt_text2)
            worksheet.write(row, 1, partner_name, fmt_text)
            worksheet.write(row, 2, partner_address_name, fmt_text)
            worksheet.write(row, 3, wms_transfer.province_partner_address_id.name if wms_transfer.province_partner_address_id else '', fmt_text)
            worksheet.write(row, 4, wms_transfer.sale_id.name if wms_transfer.sale_id else '', fmt_text2)
            worksheet.write(row, 5, product.default_code or '', fmt_text2)
            worksheet.write(row, 6, product.name or '', fmt_text)
            worksheet.write_number(row, 7, transfer_line.bultos, fmt_dec2)
            worksheet.write_number(row, 8, bultos_pendientes, fmt_dec2)
            worksheet.write_number(row, 9, uxb, fmt_int)
            worksheet.write_number(row, 10, unidades_demandadas, fmt_int)
            worksheet.write_number(row, 11, unidades_pendientes, fmt_int)
            worksheet.write_number(row, 12, transfer_line.bultos_available, fmt_dec2)
            worksheet.write_number(row, 13, transfer_line.available_percent, fmt_int)
            worksheet.write(row, 14, categoria, fmt_text)
            worksheet.write(row, 15, wms_transfer.name or '', fmt_text)
            worksheet.write(row, 16, estado, fmt_text2)
            worksheet.write(row, 17, wms_transfer.company_id.name or '', fmt_text2)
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