# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
import math
import re
from datetime import timedelta
import logging
_logger = logging.getLogger(__name__)

class SaleOrderTipoVentaWizard(models.TransientModel):
    _name = 'sale.order.tipo.venta.wizard'
    _description = 'Wizard: Modificatión Tipo de Venta, Compañía, Lista de Precios y Condición de Venta'

    sale_id = fields.Many2one('sale.order', string='Pedido de venta', required=True)
    company_id = fields.Many2one('res.company', string='Compañía', required=True)
    condicion_m2m_id = fields.Many2one('condicion.venta', string='Condición de Venta', required=True)
    pricelist_id = fields.Many2one('product.pricelist', string='Lista de Precios', required=True)

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        active_id = self.env.context.get('active_id')
        sale = self.env['sale.order'].browse(active_id)
        if not sale or sale._name != 'sale.order':
            raise UserError(_('Este asistente debe abrirse desde un pedido de venta.'))

        res.update({
            'sale_id': sale.id,
            'condicion_m2m_id': sale.condicion_m2m.id,
            'company_id': sale.company_id.id,
            'pricelist_id': sale.pricelist_id.id,
        })
        return res
            
    @api.onchange('company_id')
    def _onchange_company_id(self):
        if not self.company_id:
            return {}

        if self.company_id.id == 1:  # Producción B
            domain = {
                'condicion_m2m_id': [('name', '=', 'TIPO 3')],
                'pricelist_id': [('list_default_b', '=', True)],
            }
            # si no viene seteado desde default_get, lo seteo
            if self.condicion_m2m_id.name != 'TIPO 3':
                self.condicion_m2m_id = self.env['condicion.venta'].search([('name', '=', 'TIPO 3')], limit=1)
                self.pricelist_id = self.env['product.pricelist'].search([('list_default_b', '=', True)], limit=1)
        else:
            domain = {
                'condicion_m2m_id': [('name', '!=', 'TIPO 3')],
                'pricelist_id': [('list_default_b', '!=', True)],
            }
            # si el valor actual no cumple el dominio, lo corrijo
            if self.condicion_m2m_id and self.condicion_m2m_id.name == 'TIPO 3':
                self.condicion_m2m_id = self.env['condicion.venta'].search([('name', '!=', 'TIPO 3')], limit=1)
                self.pricelist_id = self.env['product.pricelist'].search([('list_default_b', '!=', True)], limit=1)
        return {'domain': domain}        

    def action_confirm(self):
        self.ensure_one()
        sale = self.sale_id
        self._validate_partner_province()
        if not self.pricelist_id:
            raise UserError(_('No se encontró una lista de precios válida para la compañía seleccionada.'))
        
        if sale.state in ['draft', 'cancel']:
            raise UserError(_('Esta Acción no se puede realizar en un pedido que está en estado borrador, solo cuando ya fue confirmado.'))

        #cambiar el warehouse si corresponde
        warehouse = False
        if self.company_id.id == 1:  # Producción B
            warehouse = self.env['stock.warehouse'].search([('company_id', '=', 1)], limit=1)
        else:
            warehouse = self.env['stock.warehouse'].search([('company_id', '=', self.company_id.id)], limit=1)
        if not warehouse:
            raise UserError(_('No se encontró un almacén para la compañía %s. Verifique su configuración de Almacenes.') % self.company_id.name)

        old_sale_name = sale.name
        new_sale_name = self._get_new_sale_name(sale, self.company_id)

        sale.write({
            'company_default': self.company_id.id,
            'condicion_m2m': self.condicion_m2m_id.id,
            'pricelist_id': self.pricelist_id.id,
            'company_id': self.company_id.id,
            'warehouse_id': warehouse.id,
            'name': new_sale_name,
        })
        # agregar en el chat del pedido la modificación realizada y quien la hizo
        sale.message_post(body=_(
            'Pedido Modificado: de "%s" a "%s", Tipo de venta modificado a "%s", Compañía a "%s", Lista de Precios a "%s" por el usuario %s desde el asistente de modificación de tipo de venta.') % (
            old_sale_name,
            new_sale_name,
            self.condicion_m2m_id.name,
            self.company_id.name,
            self.pricelist_id.name,
            self.env.user.name,
        ))
        #recompute taxes
        sale._compute_tax_id()
        sale.update_prices_change()
        return {'type': 'ir.actions.act_window_close'}
    
    def _validate_partner_province(self):
        if self.sale_id.partner_shipping_id and self.sale_id.partner_shipping_id.state_id.code == 'N':
            if self.condicion_m2m_id.name != 'TIPO 1':
                raise ValidationError(_("La dirección de entrega del cliente pertenece a la provincia de Misiones, por lo que la condición de venta debe ser TIPO 1."))

    def _get_sale_suffix_by_company(self, company):
        """
        Ajustá estos IDs según tus compañías reales.
        Ejemplo:
        Sebigus  -> S
        Bechar   -> B
        Fun Toys -> F
        Producción B -> P
        """
        suffix_by_company_id = {
            1: 'P',  # Producción B
            2: 'S',  # Sebigus
            3: 'B',  # Bechar
            4: 'F',  # Fun Toys
            5: 'K',  # Kanda Group SRL
            6: 'SM', # SMILE
            7: 'W',  # WAREHOUSE 
        }

        suffix = suffix_by_company_id.get(company.id)
        if not suffix:
            raise UserError(_('No hay sufijo configurado para la compañía %s.') % company.name)

        return suffix

    def _get_new_sale_name(self, sale, company):
        suffix = self._get_sale_suffix_by_company(company)
        old_name = (sale.name or '').strip()
        # normalizar cualquier variante de guion (en-dash, em-dash) a "-"
        old_name = re.sub(r'[\u2010-\u2015]', '-', old_name)
        # Caso normal: S54948 - S  /  S54948 - SM
        match = re.match(r'^(.*?)\s*-\s*[A-Za-z]+$', old_name)
        if match:
            base = match.group(1).strip()
            return '%s - %s' % (base, suffix)

        # Caso sin sufijo: S54948
        return '%s - %s' % (old_name, suffix)