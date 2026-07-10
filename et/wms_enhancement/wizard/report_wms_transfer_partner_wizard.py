from odoo import models, fields, api
from collections import defaultdict
from odoo.exceptions import ValidationError
from odoo.tools import float_round
from datetime import date, datetime
import base64
import io
import xlsxwriter, logging
from . import excel
_logger = logging.getLogger(__name__)


class ReportWmsTransferPartnerWizard(models.TransientModel):
    _name = 'report.wms.transfer.partner.wizard'
    _description = 'Reporte de Venta para Clientes WMS'

    temporada = fields.Selection(string='Temporada', selection=[
        ('t_nino_2026', 'Temporada Niño 2026'),
        ('t_nav_2026', 'Temporada Navidad 2026'),
    ], required=True, default='t_nino_2026', help='Seleccionar la temporada para el reporte')  
    parent_ids = fields.Many2many(
        comodel_name='res.partner',
        relation='report_wms_transfer_partner_wizard_parent_rel',
        column1='wizard_id',
        column2='partner_id',
        string='Dirección de Entrega', 
    )
    partner_ids = fields.Many2many(
        comodel_name='res.partner',
        relation='report_wms_transfer_partner_wizard_partner_rel',
        column1='wizard_id',
        column2='partner_id',
        string='Clientes',
    )
    category_ids = fields.Many2many('product.category', string='Categorías de Producto', help='Filtrar por categorías de producto', domain=[('parent_id', '=', False)])
    option = fields.Selection(string='Opción', selection=[
        ('forline', 'Reporte por Línea de Venta'),
        ('forgroup', 'Reporte Resumido por Dirección de Entrega'),
    ], required=True, default='forline', help='Seleccionar la opción de reporte')
    type = fields.Selection(string='Tipo de Reporte', selection=[
        ('pending', 'Pendientes de Envío'),
        ('delivered', 'Entregadas'),
        ('all', 'Todas'),
    ], required=True, default='pending', help='Seleccionar el tipo de reporte')
    type_partner = fields.Selection(string='Tipo de Cliente', selection=[
        ('all', 'Todos'),
        ('general', 'General'),
        ('gc', 'Grandes Cadenas'),
        ('marketing', 'Marketing'),
    ], required=True, default='general', help='Seleccionar el tipo de cliente para el reporte')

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
        
    def action_generar_excel(self):
        if self.option == 'forline':
            data = self._generar_reporte_por_linea()
        else:
            data = self._generar_reporte_resumido_direccion_entrega()
        
        return data

    def _generar_reporte_por_linea(self):
        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output, {'constant_memory': True})
        worksheet = workbook.add_worksheet('Ventas por Línea')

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
        # TITULO
        # =========================
        cantidad_col = 10
        titulo_cliente = ", ".join([partner.name for partner in self.partner_ids]) if self.partner_ids else 'TODOS LOS CLIENTES'
        worksheet.merge_range(0, 0, 0, cantidad_col, titulo_cliente.upper(), fmt_title)
        # =========================
        # ENCABEZADOS
        # =========================
        worksheet.set_column(0, 0, 40)  # CLIENTE
        worksheet.set_column(1, 1, 40)  # DIRECCIÓN DE ENTREGA
        worksheet.set_column(2, 2, 10)  # CODIGO DE PRODUCTO
        worksheet.set_column(3, 3, 70)  # PRODUCTO
        worksheet.set_column(4, 4, 30)  # CATEGORÍA DE PRODUCTO
        worksheet.set_column(5, 5, 15)  # BULTO DEMANDA
        worksheet.set_column(6, 6, 10)  # UXB
        worksheet.set_column(7, 7, 15)  # DEMANDA INCIAL
        worksheet.set_column(8, 8, 15)  # PENDIENTE
        worksheet.set_column(9, 9, 15)  # EN PREPARACIÓN
        worksheet.set_column(10, 10, 20)  # DISPONIBILIDAD

        headers = [
            'CLIENTE', 
            'DIRECCIÓN DE ENTREGA', 
            'CODIGO',
            'PRODUCTO',
            'CATEGORÍA DE PRODUCTO',
            'DEMANDA EN BULTO',
            'UxB',
            'DEMANDA INICIAL',
            'PENDIENTE',
            'EN PREPARACIÓN',
            'DISPONIBILIDAD',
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
            
        tag_gc = self.env['res.partner.category'].search([('name', '=', 'GC')], limit=1)
        tag_marketing = self.env['res.partner.category'].search([('name', '=', 'Marketing')], limit=1)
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
        # LABELS DE SELECTION UNA SOLA VEZ
        # =========================
        line_availability_selection = dict(self.env['wms.transfer.line']._fields['availability']._description_selection(self.env))


        # =========================
        # ESCRITURA DEL EXCEL
        # =========================
        for line in wms_transfer_line_ids:
            wms_transfer = line.transfer_id
            product = line.product_id
            if not wms_transfer or not product:
                continue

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

            availability = line_availability_selection.get(line.availability, line.availability or '')

            worksheet.write(row, 0, partner_name, fmt_text)
            worksheet.write(row, 1, partner_address_name, fmt_text)
            worksheet.write(row, 2, product.default_code or '', fmt_text)
            worksheet.write(row, 3, product.name or '', fmt_text)
            worksheet.write(row, 4, category_father_name or '', fmt_text)
            worksheet.write_number(row, 5, line.bultos or 0.0, fmt_dec2)
            worksheet.write_number(row, 6, line.uxb or 0.0, fmt_int)
            worksheet.write_number(row, 7, line.qty_demand, fmt_int)
            worksheet.write_number(row, 8, line.qty_pending or 0.0, fmt_int)
            worksheet.write_number(row, 9, line.qty_preparation or 0.0, fmt_int)
            worksheet.write(row, 10, availability, fmt_text)
            row += 1
        workbook.close()
        output.seek(0)

        archivo_excel   = base64.b64encode(output.read())
        partner_names   = ", ".join([partner.name for partner in self.partner_ids])
        date_str = fields.Date.today().strftime('%d-%m-%Y')
        attachment = self.env['ir.attachment'].create({
            'name': f'Reporte {partner_names.lower()} - {date_str}.xlsx',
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

    def _generar_reporte_resumido_direccion_entrega(self):
        self.ensure_one()

        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output, {'constant_memory': True})
        worksheet = workbook.add_worksheet('Resumen por Dirección')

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

        fmt_text = workbook.add_format({
            'border': 1,
            'align': 'left',
            'valign': 'vcenter',
        })

        fmt_int = workbook.add_format({
            'border': 1,
            'align': 'center',
            'valign': 'vcenter',
            'num_format': '0',
        })

        fmt_dec2 = workbook.add_format({
            'border': 1,
            'align': 'center',
            'valign': 'vcenter',
            'num_format': '0.00',
        })

        # =========================
        # TITULO
        # =========================
        cantidad_col = 10

        titulo_cliente = ", ".join([partner.name for partner in self.partner_ids]) if self.partner_ids else 'TODOS LOS CLIENTES'
        worksheet.merge_range(0, 0, 0, cantidad_col, titulo_cliente.upper(), fmt_title)

        # =========================
        # ENCABEZADOS
        # =========================
        worksheet.set_column(0, 0, 40)  # CLIENTE
        worksheet.set_column(1, 1, 40)  # DIRECCIÓN DE ENTREGA
        worksheet.set_column(2, 2, 15)  # CODIGO DE PRODUCTO
        worksheet.set_column(3, 3, 70)  # PRODUCTO
        worksheet.set_column(4, 4, 30)  # CATEGORÍA DE PRODUCTO
        worksheet.set_column(5, 5, 15)  # BULTO DEMANDA
        worksheet.set_column(6, 6, 10)  # UXB
        worksheet.set_column(7, 7, 15)  # DEMANDA INICIAL
        worksheet.set_column(8, 8, 15)  # PENDIENTE
        worksheet.set_column(9, 9, 15)  # EN PREPARACIÓN
        worksheet.set_column(10, 10, 20)  # DISPONIBILIDAD

        headers = [
            'CLIENTE',
            'DIRECCIÓN DE ENTREGA',
            'CODIGO',
            'PRODUCTO',
            'CATEGORÍA DE PRODUCTO',
            'DEMANDA EN BULTO',
            'UxB',
            'DEMANDA INICIAL',
            'PENDIENTE',
            'EN PREPARACIÓN',
            'DISPONIBILIDAD',
        ]

        for col, h in enumerate(headers):
            worksheet.write(1, col, h, fmt_header)

        # =========================
        # FECHAS POR TEMPORADA
        # =========================
        if self.temporada == 't_nino_2026':
            date_from = datetime(2026, 3, 1, 0, 0, 0)
            date_to = datetime(2026, 9, 1, 0, 0, 0)
        elif self.temporada == 't_nav_2026':
            date_from = datetime(2026, 9, 1, 0, 0, 0)
            date_to = datetime(2027, 3, 1, 0, 0, 0)
        else:
            raise ValidationError("Temporada inválida.")

        # =========================
        # DOMAIN DIRECTO SOBRE LINEAS
        # =========================
        transfer_line_domain = [
            ('transfer_id.state', '!=', 'cancel'),
            ('transfer_id.create_date', '>=', date_from),
            ('transfer_id.create_date', '<', date_to),
            ('product_id', '!=', False),
            ('qty_demand', '>', 0),
        ]

        if self.partner_ids:
            transfer_line_domain += [
                ('transfer_id.partner_id', 'in', self.partner_ids.ids)
            ]

        if self.parent_ids:
            transfer_line_domain += [
                ('transfer_id.partner_address_id', 'in', self.parent_ids.ids)
            ]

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
            order='product_id, id'
        )

        if not wms_transfer_line_ids:
            raise ValidationError(
                "No se encontraron líneas de transferencia para los criterios seleccionados."
            )

        # =========================
        # PREFETCH
        # =========================
        wms_transfer_line_ids.mapped('transfer_id.partner_id.parent_id')
        wms_transfer_line_ids.mapped('transfer_id.partner_address_id')
        wms_transfer_line_ids.mapped('product_id.categ_id.parent_id')

        # =========================
        # LABELS DE SELECTION
        # =========================
        line_availability_selection = dict(
            self.env['wms.transfer.line']
            ._fields['availability']
            ._description_selection(self.env)
        )

        # =========================
        # AGRUPAR POR DIRECCIÓN DE ENTREGA + PRODUCTO
        # =========================
        grouped_lines = {}

        for line in wms_transfer_line_ids:
            transfer = line.transfer_id
            product = line.product_id

            if not transfer or not product:
                continue

            partner = transfer.partner_id
            partner_address = transfer.partner_address_id

            key = (
                partner_address.id if partner_address else 0,
                product.id,
            )

            if key not in grouped_lines:
                grouped_lines[key] = {
                    'partner': partner,
                    'partner_address': partner_address,
                    'product': product,
                    'bultos': 0.0,
                    'uxb': line.uxb or 0.0,
                    'qty_demand': 0.0,
                    'qty_pending': 0.0,
                    'qty_preparation': 0.0,
                    'availability': line.availability,
                }

            grouped_lines[key]['bultos'] += line.bultos or 0.0
            grouped_lines[key]['qty_demand'] += line.qty_demand or 0.0
            grouped_lines[key]['qty_pending'] += line.qty_pending or 0.0
            grouped_lines[key]['qty_preparation'] += line.qty_preparation or 0.0

        # =========================
        # ESCRITURA DEL EXCEL
        # =========================
        row = 2
        for data in sorted(
            grouped_lines.values(),
            key=lambda d: (
                d['partner_address'].name or '' if d['partner_address'] else '',
                d['product'].default_code or '',
                d['product'].name or '',
            )
        ):
            partner = data['partner']
            partner_address = data['partner_address']
            product = data['product']

            if partner:
                parent_name = partner.parent_id.name or ""
                child_name = partner.name or ""

                if partner.company_type == "person" and parent_name:
                    partner_name = "%s / %s" % (parent_name, child_name)
                else:
                    partner_name = child_name
            else:
                partner_name = ""

            partner_address_name = partner_address.name if partner_address else ""

            categ = product.categ_id
            if categ:
                category_father_name = categ.parent_id.name if categ.parent_id else categ.name
            else:
                category_father_name = ""

            availability = line_availability_selection.get(
                data['availability'],
                data['availability'] or ''
            )

            worksheet.write(row, 0, partner_name, fmt_text)
            worksheet.write(row, 1, partner_address_name, fmt_text)
            worksheet.write(row, 2, product.default_code or '', fmt_text)
            worksheet.write(row, 3, product.name or '', fmt_text)
            worksheet.write(row, 4, category_father_name or '', fmt_text)
            worksheet.write_number(row, 5, data['bultos'] or 0.0, fmt_dec2)
            worksheet.write_number(row, 6, data['uxb'] or 0.0, fmt_int)
            worksheet.write_number(row, 7, data['qty_demand'] or 0.0, fmt_int)
            worksheet.write_number(row, 8, data['qty_pending'] or 0.0, fmt_int)
            worksheet.write_number(row, 9, data['qty_preparation'] or 0.0, fmt_int)
            worksheet.write(row, 10, availability or '', fmt_text)
            row += 1

        workbook.close()
        output.seek(0)

        archivo_excel = base64.b64encode(output.read())
        partner_names = ", ".join([partner.name for partner in self.partner_ids]) if self.partner_ids else 'todos_los_clientes'
        date_str = fields.Date.today().strftime('%d-%m-%Y')
        attachment = self.env['ir.attachment'].create({
            'name': f'Reporte {partner_names.lower()} - {date_str}.xlsx',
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
