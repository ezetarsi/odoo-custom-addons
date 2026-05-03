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

        Solo partners activos, tipo empresa, con CUIT válido.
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
            AND COALESCE(vat, '') <> ''
            AND (
                    company_type = 'company'
                    OR is_company IS TRUE
            )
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
        
        #verificar que todo en ar.padron.iibb esten con arba_verified = True todos los del período, sino tirar error indicando que hay que revisar esos registros antes de continuar
        ar_padron_iibb = self.env['ar.padron.iibb'].search([
            ('period', '=', period),
            ('arba_verified', '=', False),
        ])
        if ar_padron_iibb:
            raise UserError(_("Hay %s registros en el padrón de IIBB para el período %s que no han sido verificados con ARBA. Por favor espere a que termine la verificación antes de continuar.") % (len(ar_padron_iibb), period))

        # 1) Buscar solo empresas activas con CUIT válido
        partners_by_cuit, all_partner_ids, invalid_partners = self._get_company_partners_by_cuit()

        if not partners_by_cuit:
            raise UserError(_("No hay empresas activas con CUIT válido."))

        cuits = list(partners_by_cuit.keys())

        # 2) Buscar padrón solo para esos CUITs
        padron_map = self._get_padron_map_sql(cuits, period)

        # 3) Crear pendientes si faltan en padrón
        missing_cuits = [
            cuit for cuit in cuits
            if cuit not in padron_map
        ]

        created_pending = 0
        if missing_cuits:
            created_pending = self._create_missing_padron_pending_sql(
                missing_cuits,
                period
            )
            self.env.cr.commit()

            # Refrescar mapa luego de crear pendientes
            padron_map = self._get_padron_map_sql(cuits, period)

        # 4) Detectar CUITs todavía no verificados por ARBA
        pending_cuits = []

        for cuit in cuits:
            padron = padron_map.get(cuit)

            if not padron:
                pending_cuits.append(cuit)
                continue

            if not padron["arba_verified"]:
                pending_cuits.append(cuit)

        # 5) Buscar alícuotas ARBA ya existentes
        existing_keys = self._get_existing_arba_alicuot_keys_sql(
            all_partner_ids,
            COMPANY_IDS,
            desde,
            hasta,
            tag_arba.id,
        )

        # 6) Preparar creación solo para CUITs verificados y con alícuota distinta de cero
        create_vals = []
        errors = list(invalid_partners)

        verified_cuits = 0
        zero_cuits = 0
        skipped_pending = 0

        for cuit, partner_ids in partners_by_cuit.items():
            padron = padron_map.get(cuit)

            if not padron:
                errors.append("No se encontró padrón para CUIT %s" % cuit)
                continue

            if not padron["arba_verified"]:
                skipped_pending += 1
                continue

            verified_cuits += 1

            arba_per = self._to_float_ar(padron["perception_arba"])
            arba_ret = self._to_float_ar(padron["retention_arba"])

            if arba_per == 0 and arba_ret == 0:
                zero_cuits += 1
                continue

            for partner_id in partner_ids:
                for company_id in COMPANY_IDS:
                    key_arba = (partner_id, company_id, tag_arba.id)

                    if key_arba in existing_keys:
                        continue

                    create_vals.append({
                        'partner_id': partner_id,
                        'company_id': company_id,
                        'tag_id': tag_arba.id,
                        'alicuota_percepcion': arba_per,
                        'alicuota_retencion': arba_ret,
                        'from_date': desde,
                        'to_date': hasta,
                    })

                    existing_keys.add(key_arba)

        # 7) Crear alícuotas en bloque
        create_count = 0

        if create_vals:
            self.env['res.partner.arba_alicuot'].with_context(
                allowed_company_ids=COMPANY_IDS
            ).sudo().create(create_vals)

            create_count = len(create_vals)

        # 8) Mensaje final
        msg = (
            "Período: %s\n"
            "Empresas con CUIT válido: %s\n"
            "CUITs verificados ARBA: %s\n"
            "CUITs pendientes ARBA: %s\n"
            "CUITs creados como pendientes en padrón: %s\n"
            "CUITs verificados con alícuota cero: %s\n"
            "Alícuotas ARBA creadas: %s"
        ) % (
            period,
            len(cuits),
            verified_cuits,
            len(pending_cuits),
            created_pending,
            zero_cuits,
            create_count,
        )

        if errors:
            msg += "\n\nErrores:\n%s" % "\n".join(errors[:50])

        if pending_cuits:
            msg += (
                "\n\nHay CUITs pendientes de verificar con ARBA. "
                "Dejá correr el cron y luego ejecutá nuevamente esta acción."
            )

        notification_type = "success"
        if pending_cuits or errors:
            notification_type = "warning"

        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Consulta ARBA"),
                "message": msg,
                "type": notification_type,
                "sticky": True,
            }
        }