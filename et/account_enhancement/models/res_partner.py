# -*- coding: utf-8 -*-
from odoo import models, fields, _, api
from collections import OrderedDict
from dateutil.relativedelta import relativedelta
from odoo.exceptions import AccessError, UserError, ValidationError
import logging, json
from datetime import date, datetime
from odoo.tools.misc import format_date, format_amount
from odoo.tools.float_utils import float_compare
_logger = logging.getLogger(__name__)
from calendar import monthrange
from pyafipws.iibb import IIBB
import logging
_logger = logging.getLogger(__name__)


COMPANY_IDS = [2, 3, 4] # Reemplazar con los IDs reales de las compañías a actualizar
COMPANY_PRODUCCION_B_ID = 1 # Compañía Producción B: no puede operar con clientes de Misiones
MISIONES_STATE_CODE = 'N' # Código AFIP de la Provincia de Misiones
USUARIO_ARBA = "30708077034"
CONTRASENA_ARBA = "Funtoys0205"
ARBA_PROD_URL = "https://dfe.arba.gov.ar/DomicilioElectronico/SeguridadCliente/dfeServicioConsulta.do"

class ResPartnerInherit(models.Model):
    _inherit = 'res.partner'
    
    diario_prov_afip_import_id = fields.Selection(string='Diario Proveedor', selection=[
        ('lavalle', 'FACTURAS PROVEEDORES LAVALLE'),
        ('deposito', 'FACTURAS PROVEEDORES DEPOSITO'),
        ('smile', 'FACTURAS PROVEEDORES SMILES'),
    ], help='Seleccionar el diario para facturas de proveedor AFIP Import', default = 'lavalle')
    cuenta_prov_afip_import_id = fields.Many2one('account.account', string='Cuenta Proveedor', help='Seleccionar la cuenta para facturas de proveedor AFIP Import')
    mail_alternative = fields.Char(string='Email Alternativo', help='Email alternativo para envíos de comprobantes y notificaciones.')
    mail_alternative_b = fields.Char(string='Email Alternativo B', help='Segundo email alternativo para envíos de comprobantes y notificaciones.')
    company_ids = fields.Many2many(
        'res.company',
        string='Compañías Permitidas',
        help='Compañías que pueden usar este partner.',
        copy=False
    )
    is_misiones = fields.Boolean(
        string='Provincia de Misiones',
        compute='_compute_is_misiones',
        help='La provincia del partner es Misiones, por lo que no se permite la Compañía Producción B.'
    )
    available_company_ids = fields.Many2many(
        'res.company',
        relation='res_partner_available_company_rel',
        column1='partner_id',
        column2='company_id',
        string='Compañías Disponibles',
        compute='_compute_available_company_ids',
        store=False,
        help='Compañías asignables según la provincia del partner. Acota el dominio de "Compañías Permitidas".'
    )

    @api.depends('state_id')
    def _compute_is_misiones(self):
        for record in self:
            record.is_misiones = bool(record.state_id) and record.state_id.code == MISIONES_STATE_CODE

    @api.depends('state_id')
    def _compute_available_company_ids(self):
        companies = self.env['res.company'].sudo().search([])
        for record in self:
            if record.is_misiones:
                record.available_company_ids = companies.filtered(lambda c: c.id != COMPANY_PRODUCCION_B_ID)
            else:
                record.available_company_ids = companies

    def action_resumen_composicion(self):
        """Abrir facturas del cliente (y contactos hijos) en vista tree personalizada."""
        self.ensure_one()
        action = self.env.ref('account_enhancement.action_partner_invoices_tree').read()[0]
        # facturas cliente + NC cliente, solo publicadas; incluye partner y sus hijos
        action['domain'] = [
            ('move_type', 'in', ['out_invoice']),
            ('state', '=', 'posted'),
            ('partner_id', 'child_of', self.commercial_partner_id.id),
        ]
        # orden por fecha de factura (reciente primero)
        action['context'] = {
            'search_default_group_by_partner': 0,
            'search_default_open': 0,
            'default_move_type': 'out_invoice',
        }
        return action
    
    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        for rec in records:
            if rec.vat:
                #if rec.verificar_cuit_duplicado(rec.vat):
                #    raise ValidationError(_("El CUIT %s ya existe en otro partner. Por favor, ingrese un CUIT único para el partner %s.") % (rec.vat, rec.name))
                rec.update_iibb()
                rec.update_company_ids()
        return records

    def write(self, vals):
        res = super().write(vals)
        if 'vat' in vals:
            for rec in self:
                if rec.vat:
                    #if rec.verificar_cuit_duplicado(rec.vat):
                    #    raise ValidationError(_("El CUIT %s ya existe en otro partner. Por favor, ingrese un CUIT único para el partner %s.") % (rec.vat, rec.name))
                    rec.update_iibb()
        return res

    def update_company_ids(self):
        for record in self:
            if not record.company_ids and record.is_company:
                company_ids = [1, 2, 3, 4]
                if record.state_id and record.state_id.code == 'N':
                    company_ids = [2, 3, 4]
                record.company_ids = self.env['res.company'].sudo().search([('id', 'in', company_ids)])

    def _misiones_company_error(self):
        return _(
            "No se puede asignar la Compañía Producción B a un Cliente cuya dirección esté "
            "en la Provincia de Misiones. Quite la compañía de 'Compañías Permitidas' o "
            "corrija la provincia del cliente."
        )

    @api.constrains('company_ids', 'is_company', 'state_id')
    def _check_company_ids_misiones(self):
        """Bloquea el guardado (alta y edición) de un cliente de Misiones con la Compañía Producción B."""
        for record in self:
            if not record.is_company or not record.company_ids:
                continue
            if record.is_misiones and COMPANY_PRODUCCION_B_ID in record.company_ids.ids:
                raise ValidationError(record._misiones_company_error())

    @api.onchange('company_ids', 'is_company', 'state_id')
    def _check_company_ids(self):
        """Aviso inmediato en el formulario: quita la Compañía Producción B si el cliente es de Misiones."""
        for record in self:
            if not record.is_company or not record.company_ids:
                continue
            if record.is_misiones and COMPANY_PRODUCCION_B_ID in record.company_ids.ids:
                record.company_ids -= self.env['res.company'].browse(COMPANY_PRODUCCION_B_ID)
                return {'warning': {
                    'title': _("Compañía no permitida"),
                    'message': record._misiones_company_error(),
                }}

    def update_iibb(self):
        """Sugerir diario y cuenta para facturas de proveedor AFIP Import según CUIT."""
        for partner in self:
            if not partner.vat:
                return # Si no hay CUIT, no hacer nada

            cuit = ''.join(ch for ch in partner.vat if ch.isdigit()) # Extraer solo dígitos del CUIT
            if len(cuit) != 11:
                raise ValidationError(_("El CUIT debe tener 11 dígitos. Por favor, ingrese un CUIT válido para el partner %s.") % partner.name)
            #ACTUALIZAR AGIP
            partner.update_iibb_agip_arba()
            
    def update_iibb_agip_arba(self):
        """ACTUALIZAR EL ALICUOTA DE ARBA Y AGIP SEGUN CUIT."""
    
        date_today = date.today()
        date_from = date(date_today.year, date_today.month, 1)
        date_to = date_from + relativedelta(months=1, days=-1)
        cuit = ''.join(ch for ch in (self.vat or '') if ch.isdigit())
        period_key = f"{date_today.month:02d}-{date_today.year}"

        tag_agip_id = self.env['account.account.tag'].search([('name', '=', 'Ret/Perc IIBB AGIP')], limit=1)
        tag_arba_id = self.env['account.account.tag'].search([('name', '=', 'Ret/Perc IIBB ARBA')], limit=1)
        if not tag_agip_id:
            raise UserError(_("No se encontró el tag 'Ret/Perc IIBB AGIP'. Por favor, cree este tag antes de actualizar las alícuotas de AGIP."))
        if not tag_arba_id:
            raise UserError(_("No se encontró el tag 'Ret/Perc IIBB ARBA'. Por favor, cree este tag antes de actualizar las alícuotas de ARBA."))
        padron_iibb = self.env['ar.padron.iibb'].search([('cuit', '=', cuit), ('period', '=', period_key)], limit=1)
        if padron_iibb:
            for company in COMPANY_IDS:
                alicuotas_arba = self.env['res.partner.arba_alicuot'].search([('partner_id','=',self.id), ('company_id','=',company), 
                                                                            ('from_date','=',date_from), ('to_date','=',date_to), ('tag_id','=',tag_arba_id.id)], limit=1)

                alicuotas_agip = self.env['res.partner.arba_alicuot'].search([('partner_id','=',self.id), ('company_id','=',company), 
                                                                            ('from_date','=',date_from), ('to_date','=',date_to), ('tag_id','=',tag_agip_id.id)], limit=1)
                if not alicuotas_arba:
                    if padron_iibb.perception_arba > 0 or padron_iibb.retention_arba > 0:
                        self.create_res_partner_alicuot(company, tag_arba_id.id, padron_iibb.perception_arba, padron_iibb.retention_arba, date_from, date_to)
                if not alicuotas_agip:
                    if padron_iibb.perception_agip > 0 or padron_iibb.retention_agip > 0:
                        self.create_res_partner_alicuot(company, tag_agip_id.id, padron_iibb.perception_agip, padron_iibb.retention_agip, date_from, date_to)
                        
    def create_res_partner_alicuot(self, company_id, tag_id, perception, retention, date_from, date_to):
        """Crear registro de alícuota de ARBA O AGIP para el partner. SQL directo para evitar lógica extra de creación y validación."""
        sql = """INSERT INTO res_partner_arba_alicuot
            (
                partner_id,
                tag_id,
                company_id,
                from_date,
                to_date,
                alicuota_percepcion,
                alicuota_retencion,
                create_uid,
                create_date,
                write_uid,
                write_date
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW(), %s, NOW())""" 
        self.env.cr.execute(sql, (self.id, tag_id, company_id, date_from, date_to, perception, retention, self.env.uid, self.env.uid))

    def verificar_padron_iibb_arba(self, cuit, period_key):
        hoy = date.today()
        desde = hoy.replace(day=1)
        hasta = hoy.replace(day=monthrange(hoy.year, hoy.month)[1])
        iibb = IIBB()
        iibb.Usuario = USUARIO_ARBA
        iibb.Password = CONTRASENA_ARBA
        iibb.Conectar(url=ARBA_PROD_URL)

        try:
            ok = iibb.ConsultarContribuyentes(
                desde.strftime("%Y%m%d"),
                hasta.strftime("%Y%m%d"),
                cuit
            )
        except Exception as e:
            _logger.error("Error consultando ARBA para CUIT %s: %s", cuit, str(e))
            return None

        if not ok:
            return None

        leido = iibb.LeerContribuyente()
        if not leido:
            return None

        alicuota_percepcion = self._to_float_ar(iibb.AlicuotaPercepcion)
        alicuota_retencion = self._to_float_ar(iibb.AlicuotaRetencion)

        padron_model = self.env['ar.padron.iibb']
        existing = padron_model.search([
            ('cuit', '=', cuit),
            ('period', '=', period_key),
        ], limit=1)

        vals = {
            'cuit': cuit,
            'period': period_key,
            'perception_arba': alicuota_percepcion,
            'retention_arba': alicuota_retencion,
            'arba_verified': True,
        }

        if existing:
            existing.write(vals)
        else:
            vals.update({
                'perception_agip': 0.0,
                'retention_agip': 0.0,
            })
            padron_model.create(vals)

        if alicuota_percepcion == 0 and alicuota_retencion == 0:
            return None

        return {
            "perception_arba": alicuota_percepcion,
            "retention_arba": alicuota_retencion,
        }
    
    def _to_float_ar(self, value):
        """Convertir string numérico con formato argentino a float."""
        if isinstance(value, (int, float)):
            return float(value)
        if not value:
            return 0.0
        try:
            # Eliminar puntos de miles y reemplazar coma decimal por punto
            normalized = value.replace('.', '').replace(',', '.')
            return float(normalized)
        except ValueError:
            _logger.error("No se pudo convertir el valor '%s' a float", value)
            return 0.0
        
    def verificar_cuit_duplicado(self, cuit):
        """Verificar si el CUIT ya existe en otro partner."""
        if not cuit:
            return False
        cuit_digits = ''.join(ch for ch in cuit if ch.isdigit()) #ejemplo: "20-12345678-9" -> "20123456789"
        if len(cuit_digits) != 11:
            return False
        existing = self.env['res.partner'].search([
            ('id', '!=', self.id),
            ('vat', '!=', False),
            ('is_company', '=', True),
            ('type', '=', 'contact'),
            ('vat', 'ilike', cuit_digits[-10:]), # Buscar por los últimos 10 dígitos para evitar problemas de formato
        ], limit=1)
        return bool(existing)