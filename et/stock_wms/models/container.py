from odoo import models, fields, api, _
from odoo.http import request, content_disposition
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from io import BytesIO
from datetime import datetime
from odoo.exceptions import UserError, AccessError
import logging
import math
import requests
from itertools import groupby
from datetime import timedelta

_logger = logging.getLogger(__name__)


class Container(models.Model):
    _name = 'container'
    _description = 'Contenedor'

    name = fields.Char()
    china_purchase = fields.Many2one('china.purchase', string="Compra China")
    lines = fields.One2many('container.line', 'container', string="Productos")
    license = fields.Char()
    dispatch_number = fields.Char()
    eta = fields.Date()
    state = fields.Selection(selection=[('draft', 'Borrador'), ('sent', 'Enviado'), ('received', 'Recibido'), ('confirmed', 'Confirmado')], default='draft')
    wms_code = fields.Char()
    product_ids = fields.Many2many('product.product', compute='_compute_product_ids', string='Productos')
    items_ids = fields.Many2many(
        'product.category', string='Rubros', compute='_compute_items_ids', store=True, readonly=False,
    )
    bultos_totales = fields.Float(string="Total Bultos", compute="_compute_bultos_totales", store=True)

    @api.depends('lines.product_id')
    def _compute_product_ids(self):
        for record in self:
            record.product_ids = record.lines.mapped('product_id')
    
    def enviar(self):        
        for record in self:
            if not record.license:
                raise UserError('Debe asignar un númeor de licencia al contenedor para poder enviar el documento.')


            next_number = self.env['ir.sequence'].sudo().next_by_code('DIGIP_C')
            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json",
            }

            product_list = record.get_product_list()

            payload = {
                "Numero": f'{next_number}_{record.license}',
                "Factura": "",
                "Fecha": str(fields.Date.context_today(self)),
                "CodigoProveedor": "16571",
                "Proveedor": "ZHEJIANG YUFUN ELEC TECH CO., LTD",
                "Observacion": record.name,
                "DocumentoRecepcionTipo": "remito",
                "RecepcionTipo": "abastecimiento",
                "DocumentoRecepcionDetalleRequest": product_list
            }          
            
            
            headers["x-api-key"] = self.env['ir.config_parameter'].sudo().get_param('digipwms.key')
            response = requests.post('http://api.patagoniawms.com/v1/DocumentoRecepcion', headers=headers, json=payload)

            if response.status_code == 200:
                record.wms_code = f'{next_number}_{record.license}'
                record.state = 'sent'
            else:
                raise UserError(f'Error code: {response.status_code} - Error Msg: {response.text}')


    def anular_envio(self):
        for record in self:
            record.state = 'draft'
            record.wms_code = ''


    def recibir(self):
        for record in self:
            vals_list = []
            product_codes = record.lines.mapped('product_id.default_code')
            for line in record.lines:
                vals = {
                    'p_code': line.product_id.default_code,
                    'q_picked': 0,
                }
                vals_list.append(vals)


            headers = {
                "Content-Type": "application/json",
            }

            
            params = {
                'DocumentoNumero': record.wms_code,
            }

            headers["x-api-key"] = self.env['ir.config_parameter'].sudo().get_param('digipwms.key')
            response = requests.get("http://api.patagoniawms.com/v1/ControlCiego", headers=headers, params=params)

            if response.status_code == 200:

                data = response.json()
                if data['Estado'] in ('Guardado','Verificado') and data['Modo'] in ('Simple', 'Completo'):
                    if data['ControlCiegoDetalle']:
                        for element in data['ControlCiegoDetalle']:
                            cod_art = element['CodigoArticulo']
                            if element['CodigoArticulo'] in product_codes:            
                                for product in vals_list:
                                    if product['p_code'] == element['CodigoArticulo']:
                                        product['q_picked'] += element['Unidades']
                            else:
                                vals = {}
                                product_id = self.env['product.product'].search([('default_code', '=', element['CodigoArticulo'])], limit=1)
                                if product_id:
                                    vals['product_id'] = product_id.id
                                    vals['quantity_send'] = 0
                                    vals['quantity_picked'] = element['Unidades']
                                    self.env['container.line'].create(vals)
                                    product_codes.append(product_id.default_code)
                                    vals2 = {
                                        'p_code': product_id.default_code,
                                        'q_picked': element['Unidades'],
                                    }
                                    vals_list.append(vals2)
                                    
                        for v in vals_list:
                            for line in record.lines:
                                if v['p_code'] == line.product_id.default_code:
                                    line.quantity_picked = v['q_picked']
                    
                    record.state = 'received'
                else:
                    data = response.json()
                    raise UserError(f'El contenedor no está recibido o controlado todavía. Estado: {data["Estado"]}. Modo: {data["Modo"]}')
            else:
                raise UserError(f'No se encuentra Control Ciego para este contenedor.')
            
    
    def confirmar(self):
        for record in self:
            if record.state == 'confirmed':
                raise UserError('Contenedor ya confirmado')
            
            for line in record.lines: 
                if not record.china_purchase:
                    raise UserError('No se puede confirmar un contenedor que no tiene asociada una orden de compra china.')
                

                china_purchase_line = self.env['china.purchase.line'].search([('product_id', '=', line.product_id.id)], limit=1)

                if china_purchase_line:
                    china_purchase_line.quantity_received += line.quantity_picked

                stock_erp = self.env['stock.erp'].search([('product_id', '=', line.product_id.id)], limit=1)

                if stock_erp:

                    if line.quantity_picked >= stock_erp.enelagua_unidades:
                        stock_erp.enelagua_unidades = 0
                    else:
                        stock_erp.enelagua_unidades -= line.quantity_picked

                    stock_erp.fisico_unidades += line.quantity_picked
                    stock_erp.entregable_unidades += line.quantity_picked
                else:
                    raise UserError(f'No se encuentra el producto [{line.product_id.default_code}]{line.product_id.name} en el Stock')
                
                #CREAR LOTES EN WMS
                self.create_wms_product_lot(line.product_id, record.dispatch_number, record.eta)
            record.state = 'confirmed'

    def create_wms_product_lot(self, product_id, dispatch_number, eta):
        vals = {
            'product_id': product_id.id,
            'lot_name': dispatch_number if dispatch_number else '',
            'date': eta
        }
        self.env['wms.product.lot'].create(vals)

    @api.onchange('eta')
    def _onchange_eta(self):
        for record in self:
            if record.eta:
                if record.lines:
                    for line in record.lines:
                        stock_erp = self.env['stock.erp'].search([('product_id', '=', line.product_id.id)], limit=1)

                        if stock_erp:
                            eta = stock_erp.entrante_fecha

                            if eta:
                                if eta <= record.eta:
                                    continue
                                else:
                                    eta = record.eta
                                    stock_erp.entrante_licencia = record.license
                            else:
                                eta = record.eta
                                stock_erp.entrante_licencia = record.license
                        else:
                            raise UserError(f'No se encuentra el producto [{line.product_id.default_code}]{line.product_id.name} en el Stock')


    def get_product_list(self):
        for record in self:
            product_list = []
            if record.lines:
                for line in record.lines:
                    p_code = line.product_id.default_code
                    p_name = line.product_id.name
                    line.check_digip_product(p_code, p_name)
                    product_info = {}
                    product_info['CodigoArticulo'] = line.product_id.default_code
                    product_info['Unidades'] = line.quantity_send

                    product_list.append(product_info)

            return product_list

    @api.depends('lines.bultos', 'state')
    def _compute_bultos_totales(self):
        for record in self:
            record.bultos_totales = sum(record.lines.mapped('bultos'))

    @api.depends('lines.product_id')
    def _compute_items_ids(self):
        for record in self:
            if record.lines:
                items = record.lines.mapped('product_id.categ_id.parent_id')
                items = items.filtered(lambda c: c and c.id).ids
                record.items_ids = [(6, 0, items)]
            else:
                record.items_ids = [(5, 0, 0)]


class ContainerLine(models.Model):
    _name = 'container.line'


    name = fields.Char()
    container = fields.Many2one('container', string='Contenedor')
    product_id = fields.Many2one('product.product', string='Producto')
    product_code = fields.Char(string="Código", compute="_compute_product_code", store=True)
    product_name = fields.Char(string="Nombre", compute="_compute_product_name", store=True)
    quantity_send = fields.Integer()
    quantity_picked = fields.Integer()
    uxb = fields.Integer(string="Uxb", compute="_compute_uxb", store=True)
    bultos = fields.Float(string="Bultos", compute="_compute_bultos", store=True)


    item_code = fields.Float()
    fake_code = fields.Float()
    bar_code = fields.Float()
    dun14_master = fields.Float()
    dun14_inner = fields.Float()
    dun14_display = fields.Float()


    @api.depends('product_id')
    def _compute_product_code(self):
        for record in self:
            if record.product_id:
                record.product_code = record.product_id.default_code
            else:
                record.product_code = ''


    @api.depends('product_id')
    def _compute_product_name(self):
        for record in self:
            if record.product_id:
                record.product_name= record.product_id.name
            else:
                record.product_name = ''


    @api.depends('product_id')
    def _compute_uxb(self):
        for record in self:
            if record.product_id:
                if record.product_id.packaging_ids:
                    record.uxb = record.product_id.packaging_ids[0].qty
            else:
                record.uxb = None
    

    @api.depends('quantity_send', 'quantity_picked')
    def _compute_bultos(self):
        for record in self:
            if record.uxb:
                if record.quantity_picked > 0:
                    record.bultos = record.quantity_picked / record.uxb
                else:
                    record.bultos = record.quantity_send / record.uxb
            else:
                record.bultos = 0

    def check_digip_product(self, p_code, p_name):
        if not self.get_digip_product(p_code):
            self.post_digip_product(p_code, p_name)


    def get_digip_product(self, p_code):
        headers = {
            "Content-Type": "application/json",
        }
                
        headers["x-api-key"] = self.env['ir.config_parameter'].sudo().get_param('digipwms.key')
        url = f'https://api.v2.digipwms.com/api/v2/Articulos/{p_code}'
        response = requests.get(url, headers=headers)

        if response.status_code == 200:
            return True
        else:
            return False

    def post_digip_product(self, p_code, p_name):
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        headers["x-api-key"] = self.env['ir.config_parameter'].sudo().get_param('digipwms.key')
        url = "https://api.v2.digipwms.com/api/v2/Articulos"
        payload = {
            "codigo": p_code,
            "descripcion": f'{p_code} - {p_name}',
            "diasVidaUtil": 999999,
            "esVirtual": False,
            "usaLote": False,
            "usaSerie": False,
            "usaVencimiento": False,
            "usaPesoDeclarado": False,
            "tipoRotacion": "Alta",
            "unidadMedidas": []
        }

        response = requests.post(url, headers=headers, json=payload, timeout=20)

        if response.status_code in (200, 201):
            return True
        else:
            raise UserError(f'El articulo [{p_code}] {p_name} no existe en Digip y no se pudo crear automáticamente. ERROR: {response.text}')