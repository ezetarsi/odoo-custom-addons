import logging
import requests
import re
from odoo import api, fields, models, _
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from odoo.exceptions import UserError
from calendar import monthrange
_logger = logging.getLogger(__name__)


class ReqBcraGobAr(models.Model):
    _name = 'req.bcra.gob.ar'
    _description = 'Reporte para requerimiento BCRA.gob.ar'

    partner_id = fields.Many2one('res.partner', string='Cliente/Proveedor')
    currency_id = fields.Many2one('res.currency', string='Moneda', default=lambda self: self.env.company.currency_id)
    # CHEQUES RESUMEN
    total_rejected_checks = fields.Integer(string='Total de Cheques Rechazados')
    amount_total_rejected_checks = fields.Monetary(string='Monto Total de Cheques Rechazados', currency_field='currency_id')
    total_paid_checks = fields.Integer(string='Total de Cheques Abonados')
    amount_total_paid_checks = fields.Monetary(string='Monto Total de Cheques Abonados', currency_field='currency_id')
    situation_maxima = fields.Char(string='Situación máxima')
    #LINEAS
    check_bcra_line_ids = fields.One2many('check.bcra.gob.ar.line', 'req_bcra_id', string='Detalle de Cheques')
    debtor_bcra_line_ids = fields.One2many('debtors.bcra.gob.ar.line', 'req_bcra_id', string='Detalle de Deudores')
    
    URL_DEUDAS_HISTORICAS = 'https://api.bcra.gob.ar/CentralDeDeudores/v1.0/Deudas/Historicas/%s'
    URL_CHEQUES_RECHAZADOS = 'https://api.bcra.gob.ar/CentralDeDeudores/v1.0/Deudas/ChequesRechazados/%s'
    
    
    def _get_partner_identification_bcra(self):
        self.ensure_one()
        vat = self.partner_id.vat or ''
        identificacion = re.sub(r'\D', '', vat)
        if not identificacion:
            raise UserError(_("El partner no tiene CUIT/CUIL/CDI cargado."))
        if len(identificacion) != 11:
            raise UserError(
                _("La identificación BCRA debe tener 11 dígitos. Valor encontrado: %s")
                % identificacion
            )
        return identificacion    

    def _bcra_get_json(self, url):
        session = requests.Session()

        retries = Retry(
            total=4,
            connect=4,
            read=4,
            status=4,
            backoff_factor=2,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["GET"],
            raise_on_status=False,
        )

        adapter = HTTPAdapter(
            max_retries=retries,
            pool_connections=5,
            pool_maxsize=5,
        )

        session.mount("https://", adapter)
        session.mount("http://", adapter)

        headers = {
            "Accept": "application/json",
            "User-Agent": "Odoo15-SEBIGUS/1.0",
            "Connection": "close",
        }

        try:
            response = session.get(
                url,
                headers=headers,
                timeout=(10, 60),  # connect timeout, read timeout
            )

        except requests.exceptions.Timeout:
            raise UserError(_("Tiempo de espera agotado consultando BCRA."))

        except requests.exceptions.ConnectionError as e:
            raise UserError(_(
                "BCRA cerró la conexión sin responder.\n\n"
                "Esto suele ser temporal o por control de tráfico por IP.\n"
                "Probá nuevamente en unos minutos.\n\n"
                "Detalle técnico:\n%s"
            ) % str(e))

        except requests.exceptions.RequestException as e:
            raise UserError(_("Error consultando BCRA:\n%s") % str(e))

        # Si BCRA devuelve error HTTP, intentar mostrar mensaje real
        if response.status_code != 200:
            try:
                error_data = response.json()
            except Exception:
                error_data = response.text[:1000]

            raise UserError(_(
                "BCRA respondió con HTTP %s:\n%s"
            ) % (response.status_code, error_data))

        try:
            return response.json()
        except ValueError:
            raise UserError(_(
                "La respuesta de BCRA no es un JSON válido.\n\n"
                "Respuesta recibida:\n%s"
            ) % response.text[:1000])
    
    def _find_bcra_entity(self, entity_name):
        self.ensure_one()
        """
        Busca entidad BCRA por nombre.
        Recomendado: primero ejecutar la actualización del maestro de entidades.
        """
        if not entity_name:
            return False
        entity = self.env['entities.bcra.gob.ar'].search([('name', '=', entity_name)], limit=1)
        if entity:
            return entity
        else:
            entity = self.env['entities.bcra.gob.ar'].search([('name', 'ilike', entity_name)], limit=1)
            return entity if entity else False

    def _get_date_from_period(self, period):
        """
        Convierte período BCRA YYYYMM a último día del mes.
        Ejemplo:
        202403 -> 2024-03-31
        """
        if not period or len(period) != 6:
            return False

        year = int(period[:4])
        month = int(period[4:6])
        last_day = monthrange(year, month)[1]

        return fields.Date.to_date('%s-%s-%s' % (year, str(month).zfill(2), last_day))

    def action_fetch_debtors_bcra(self):
        """
        Consulta:
        GET https://api.bcra.gob.ar/centraldedeudores/v1.0/Deudas/Historicas/{Identificacion}

        Carga líneas en debtors.bcra.gob.ar.line
        """

        Line = self.env['debtors.bcra.gob.ar.line']
        total_created = 0
        total_updated = 0
        total_skipped = 0

        for req in self:
            identificacion = req._get_partner_identification_bcra()
            url = req.URL_DEUDAS_HISTORICAS % identificacion
            data = req._bcra_get_json(url)
            if data.get('status') != 200:
                raise UserError(_("BCRA respondió con error:\n%s") % data)

            results = data.get('results') or {}
            periodos = results.get('periodos') or []

            if not periodos:
                total_skipped += 1
                continue

            for periodo_data in periodos:
                period = str(periodo_data.get('periodo') or '').strip()
                entidades = periodo_data.get('entidades') or []

                if not period or not entidades:
                    total_skipped += 1
                    continue

                date_period = req._get_date_from_period(period)

                for entidad_data in entidades:
                    entity_name = (entidad_data.get('entidad') or '').strip()

                    if not entity_name:
                        total_skipped += 1
                        continue

                    entity = req._find_bcra_entity(entity_name)

                    observations_parts = []

                    if entidad_data.get('enRevision'):
                        observations_parts.append('En revisión')

                    if entidad_data.get('procesoJud'):
                        observations_parts.append('Proceso judicial')
    
                    vals = {
                        'req_bcra_id': req.id,
                        'partner_id': req.partner_id.id,
                        'currency_id': req.currency_id.id or self.env.company.currency_id.id,
                        'entity_name': entity_name,  # Almacena el nombre original de la entidad
                        'period': period,
                        'date': date_period,
                        'situation': str(entidad_data.get('situacion') or ''),
                        'amount': entidad_data.get('monto') or 0.0,
                        'day_overdue': entidad_data.get('diasAtrasoPago') or 0,
                        'observations': ', '.join(observations_parts) if observations_parts else False,
                        'en_revision': bool(entidad_data.get('enRevision')),
                        'proceso_jud': bool(entidad_data.get('procesoJud')),
                    }
                    
                    if entity:
                        vals['entity_id'] = entity.id

                    existing_line = Line.search([
                        ('req_bcra_id', '=', req.id),
                        ('period', '=', period),
                        ('entity_name', '=', entity_name),  # Compara también el nombre original de la entidad
                    ], limit=1)

                    if existing_line:
                        existing_line.write(vals)
                        total_updated += 1
                    else:
                        Line.create(vals)
                        total_created += 1

            # Actualizar situación máxima agarrar la situation mas alta ejemplo 1,2,3,4 y agarrar la 4
            situations = [line.situation for line in req.debtor_bcra_line_ids if line.situation.isdigit()] #ejemplo: ['1', '2', '3', '4']
            if situations:
                req.situation_maxima = max(situations, key=int)
            else:
                req.situation_maxima = 0

        message = _(
            "Deudas históricas BCRA actualizadas.\nCreadas: %s\nActualizadas: %s\nOmitidas: %s"
        ) % (total_created, total_updated, total_skipped)

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('BCRA Central de Deudores'),
                'message': message,
                'type': 'success',
                'sticky': False,
            }
        }
        

    def action_fetch_checks_bcra(self):
        """
        Consulta cheques rechazados desde BCRA.gob.ar.
        Estructura esperada:
        results -> causales -> entidades -> detalle
        Carga líneas en check.bcra.gob.ar.line
        """
        Line = self.env['check.bcra.gob.ar.line']

        total_created = 0
        total_updated = 0
        total_skipped = 0

        for req in self:
            identificacion = req._get_partner_identification_bcra()
            url = req.URL_CHEQUES_RECHAZADOS % identificacion

            data = req._bcra_get_json(url)

            if data.get('status') != 200:
                raise UserError(_("BCRA respondió con error:\n%s") % data)

            results = data.get('results') or {}
            causales = results.get('causales') or []

            if not causales:
                total_skipped += 1
                continue

            for causal_data in causales:
                causal = (causal_data.get('causal') or '').strip()
                entidades = causal_data.get('entidades') or []

                if not causal or not entidades:
                    total_skipped += 1
                    continue

                for entidad_data in entidades:
                    # En esta API entidad puede venir como número
                    detalles = entidad_data.get('detalle') or []

                    if not detalles:
                        total_skipped += 1
                        continue

                    for detalle in detalles:
                        nro_cheque = str(detalle.get('nroCheque') or '').strip()

                        if not nro_cheque:
                            total_skipped += 1
                            continue

                        fecha_rechazo = detalle.get('fechaRechazo')
                        fecha_pago = detalle.get('fechaPago')
                        fecha_pago_multa = detalle.get('fechaPagoMulta')

                        vals = {
                            'req_bcra_id': req.id,
                            'partner_id': req.partner_id.id,
                            'currency_id': req.currency_id.id or self.env.company.currency_id.id,
                            'nro_check': nro_cheque,
                            'date': fecha_rechazo or False,
                            'date_paid': fecha_pago or False,
                            'date_paid_multa': fecha_pago_multa or False,
                            'amount': detalle.get('monto') or 0.0,
                            'causal': causal,
                            'state_multa': detalle.get('estadoMulta') or '',
                            # Tus campos son Char, por eso guardo texto
                            'revision': 'Sí' if detalle.get('enRevision') else 'No',
                            'pr_jud': 'Sí' if detalle.get('procesoJud') else 'No',
                        }

                        existing_line = Line.search([
                            ('req_bcra_id', '=', req.id),
                            ('nro_check', '=', nro_cheque),
                            ('date', '=', fecha_rechazo or False),
                            ('causal', '=', causal),
                        ], limit=1)

                        if existing_line:
                            existing_line.write(vals)
                            total_updated += 1
                        else:
                            Line.create(vals)
                            total_created += 1
            
            # Actualizar informacion de cheques totales
            total_check_rejected = sum(1 for line in req.check_bcra_line_ids if line.state_multa.lower() == 'impaga')
            total_amount_check_rejected = sum(line.amount for line in req.check_bcra_line_ids if line.state_multa.lower() == 'impaga')
            total_check_aboned = sum(1 for line in req.check_bcra_line_ids if not line.state_multa or line.state_multa.lower() != 'impaga')
            total_amount_check_aboned = sum(line.amount for line in req.check_bcra_line_ids if not line.state_multa or line.state_multa.lower() != 'impaga')
            req.write({
                'total_rejected_checks': total_check_rejected,
                'amount_total_rejected_checks': total_amount_check_rejected,
                'total_paid_checks': total_check_aboned,
                'amount_total_paid_checks': total_amount_check_aboned,
            })

        message = _(
            "Cheques rechazados BCRA actualizados.\n"
            "Creados: %s\n"
            "Actualizados: %s\n"
            "Omitidos: %s"
        ) % (total_created, total_updated, total_skipped)

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('BCRA Cheques Rechazados'),
                'message': message,
                'type': 'success',
                'sticky': False,
            }
        }

class CheckBcraGobArLine(models.Model):
    _name = 'check.bcra.gob.ar.line'
    _description = 'Detalle de Cheques rechazados y abonados para requerimiento BCRA.gob.ar'
    
    req_bcra_id = fields.Many2one('req.bcra.gob.ar', string='Reporte BCRA.gob.ar')
    partner_id = fields.Many2one('res.partner', string='Cliente/Proveedor')
    currency_id = fields.Many2one('res.currency', string='Moneda')
    nro_check = fields.Char(string='Número de Cheque')
    date = fields.Date(string='Fecha del rechazo')
    amount = fields.Monetary(string='Monto', currency_field='currency_id')
    causal = fields.Char(string='Causal')
    date_paid = fields.Date(string='Fecha de Pago del Cheque')
    date_paid_multa = fields.Date(string='Fecha de Pago de Multa')
    revision = fields.Char(string='Revisión')
    state_multa = fields.Char(string='Estado de Multa')
    pr_jud = fields.Char(string='Pr/Jud')
    
    
class DebtorsBcraGobArLine(models.Model):
    _name = 'debtors.bcra.gob.ar.line'
    _description = 'Detalle de Deudores para requerimiento BCRA.gob.ar'
    
    req_bcra_id = fields.Many2one('req.bcra.gob.ar', string='Reporte BCRA.gob.ar')
    partner_id = fields.Many2one('res.partner', string='Deudor')
    currency_id = fields.Many2one('res.currency', string='Moneda')
    entity_id = fields.Many2one('entities.bcra.gob.ar', string='Entidad')
    entity_name = fields.Char(string='Nombre de Entidad')  # Campo para almacenar el nombre original de la entidad, útil si no se encuentra en el maestro
    period = fields.Char(string='Período')
    date = fields.Date(string='Fecha')
    situation = fields.Char(string='Situación')
    amount = fields.Monetary(string='Monto', currency_field='currency_id')
    day_overdue = fields.Integer(string='Días de atraso')
    observations = fields.Char(string='Observaciones')
    en_revision = fields.Boolean(string='En revisión')
    proceso_jud = fields.Boolean(string='Proceso judicial')
    