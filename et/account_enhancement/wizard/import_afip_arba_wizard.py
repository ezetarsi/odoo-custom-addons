# -*- coding: utf-8 -*-
from odoo import models, fields, api, _
from psycopg2.extras import execute_values
from odoo.exceptions import UserError
from datetime import date
from calendar import monthrange
from pyafipws.iibb import IIBB
import logging

_logger = logging.getLogger(__name__)

ARBA_PROD_URL = "https://dfe.arba.gov.ar/DomicilioElectronico/SeguridadCliente/dfeServicioConsulta.do"
COMPANY_IDS = [2, 3, 4]
USUARIO_ARBA = "30708077034"
CONTRASENA_ARBA = "Funtoys0205"


class ImportAfipArbaWizard(models.TransientModel):
    _name = 'import.afip.arba.wizard'
    _description = 'Wizard: Importar Alicuotas AFIP ARBA'

    month = fields.Selection(
        selection=[(str(i), date(1900, i, 1).strftime('%B')) for i in range(1, 13)],
        string='Mes',
        required=True,
        default=lambda self: str(fields.Date.today().month),
    )
    year = fields.Integer(
        string='Año',
        required=True,
        default=lambda self: fields.Date.today().year,
    )

    
    #HELPER METHODS
    def _to_float_ar(self, value):
        if value in (False, None, ''):
            return 0.0
        value = str(value).strip()
        if ',' in value and '.' in value:
            value = value.replace('.', '').replace(',', '.')
        elif ',' in value:
            value = value.replace(',', '.')
        try:
            return float(value)
        except Exception:
            return 0.0

    def _get_padron_map_sql(self, cuits, period):
        """
        Trae padrón solo para los CUITs necesarios.
        """
        self.ensure_one()

        if not cuits:
            return {}

        cr = self.env.cr

        cr.execute("""
            SELECT DISTINCT ON (cuit)
                id,
                cuit,
                perception_arba,
                retention_arba,
                arba_verified
            FROM ar_padron_iibb
            WHERE period = %s
            AND cuit = ANY(%s)
            ORDER BY cuit, write_date DESC NULLS LAST, id DESC
        """, (period, list(cuits)))

        result = {}

        for rec_id, cuit, perception_arba, retention_arba, arba_verified in cr.fetchall():
            result[cuit] = {
                "id": rec_id,
                "cuit": cuit,
                "perception_arba": perception_arba or 0.0,
                "retention_arba": retention_arba or 0.0,
                "arba_verified": bool(arba_verified),
            }

        return result

    def _get_existing_arba_alicuot_keys_sql(self, partner_ids, company_ids, desde, hasta, tag_arba_id):
        """
        Devuelve set de claves existentes:
        (partner_id, company_id, tag_id)
        """
        self.ensure_one()

        if not partner_ids:
            return set()

        cr = self.env.cr

        cr.execute("""
            SELECT partner_id, company_id, tag_id
            FROM res_partner_arba_alicuot
            WHERE partner_id = ANY(%s)
            AND company_id = ANY(%s)
            AND from_date = %s
            AND to_date = %s
            AND tag_id = %s
        """, (
            list(partner_ids),
            list(company_ids),
            desde,
            hasta,
            tag_arba_id,
        ))

        return {
            (partner_id, company_id, tag_id)
            for partner_id, company_id, tag_id in cr.fetchall()
        }

    def _create_missing_padron_pending_sql(self, missing_cuits, period):
        """
        Crea en ar_padron_iibb los CUITs faltantes como pendientes de verificar.
        Así el cron los toma después.
        """
        self.ensure_one()

        if not missing_cuits:
            return 0

        cr = self.env.cr
        uid = int(self.env.uid)

        rows = [(cuit, period) for cuit in sorted(set(missing_cuits))]

        execute_values(cr, """
            INSERT INTO ar_padron_iibb (
                cuit,
                period,
                perception_arba,
                retention_arba,
                perception_agip,
                retention_agip,
                arba_verified,
                create_uid,
                create_date,
                write_uid,
                write_date
            )
            SELECT
                v.cuit,
                v.period,
                0.0,
                0.0,
                0.0,
                0.0,
                FALSE,
                %s,
                NOW(),
                %s,
                NOW()
            FROM (VALUES %s) AS v(cuit, period)
            WHERE NOT EXISTS (
                SELECT 1
                FROM ar_padron_iibb p
                WHERE p.cuit = v.cuit
                AND p.period = v.period
            )
        """ % (uid, uid, "%s"), rows, page_size=1000)

        return cr.rowcount

    def _get_company_partners_by_cuit(self):
        """
        Devuelve:
        {
            '30708077034': [partner_id_1, partner_id_2],
            ...
        }

        Solo partners activos, empresa, con CUIT válido.
        """
        self.ensure_one()
        cr = self.env.cr

        cr.execute("""
            SELECT
                id,
                name,
                vat,
                regexp_replace(COALESCE(vat, ''), '[^0-9]', '', 'g') AS cuit
            FROM res_partner
            WHERE active IS TRUE
            AND is_company IS TRUE
            AND COALESCE(vat, '') <> ''
        """)

        partners_by_cuit = {}
        invalid_partners = []
        all_partner_ids = []

        for partner_id, name, vat, cuit in cr.fetchall():
            if not cuit or not cuit.isdigit() or len(cuit) != 11:
                invalid_partners.append(
                    "Partner %s tiene CUIT inválido: %s" % (name, vat)
                )
                continue

            partners_by_cuit.setdefault(cuit, [])
            partners_by_cuit[cuit].append(partner_id)
            all_partner_ids.append(partner_id)

        return partners_by_cuit, all_partner_ids, invalid_partners


    #ACTION PRINCIPAL
    def action_consultar_arba_iibb(self):
        self.ensure_one()

        hoy = date(int(self.year), int(self.month), 1)
        desde = hoy.replace(day=1)
        hasta = hoy.replace(day=monthrange(hoy.year, hoy.month)[1])
        period = "%02d-%04d" % (hoy.month, hoy.year)

        tag_arba = self.env['account.account.tag'].search([
            ('name', '=', 'Ret/Perc IIBB ARBA')
        ], limit=1)

        if not tag_arba:
            raise UserError(_("No se encontró el tag 'Ret/Perc IIBB ARBA'."))

        #traer todos los clientes con CUIT válido, aunque no estén en padrón, para luego comparar con el padrón y crear pendientes si faltan. Así el proceso es más rápido porque se limita a los clientes que realmente tenemos, y no a todos los CUITs que hay en ARBA.
        partner_ids = self.env['res.partner'].search([
            ('active', '=', True),
            ('is_company', '=', True),
            ('vat', '!=', ''),
        ])
        
        for partner in partner_ids:
            cuit = ''.join(filter(str.isdigit, partner.vat or ''))

            if len(cuit) != 11:
                continue
            _logger.info("Actualizando IIBB para partner %s (CUIT %s)", partner.name, cuit)
            partner.update_iibb()
            
        return {
            'type': 'ir.actions.act_window',
            'name': _('Consulta ARBA IIBB'),
            'res_model': 'res.partner',
            'view_mode': 'tree,form',
            'domain': [('id', 'in', partner_ids.ids)],
        }   