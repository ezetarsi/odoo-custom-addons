import logging
import requests

from odoo import api, fields, models, _
from odoo.exceptions import UserError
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
    
    #LINEAS
    check_bcra_line_ids = fields.One2many('check.bcra.gob.ar.line', 'req_bcra_id', string='Detalle de Cheques')
    debtor_bcra_line_ids = fields.One2many('debtors.bcra.gob.ar.line', 'req_bcra_id', string='Detalle de Deudores')

class EntitiesBcraGobAr(models.Model):
    _name = 'entities.bcra.gob.ar'
    _description = 'Entidades de BCRA.gob.ar'
    _rec_name = 'name'
    _order = 'code_entity asc'

    name = fields.Char(string='Nombre de la Entidad', required=True)
    code_entity = fields.Char(string='Código de la Entidad', required=True, index=True)
    active = fields.Boolean(string='Activo', default=True)
    GET_ENTITIES = 'https://api.bcra.gob.ar/cheques/v1.0/entidades'

    _sql_constraints = [
        (
            'unique_code_entity_bcra',
            'unique(code_entity)',
            'El código de entidad BCRA ya existe.'
        )
    ]


    def action_update_entities(self):
        message = ""
        for record in self:
            _logger.warning(f"Iniciando actualización de entidades BCRA para el registro ID {record.id} - {record.name}")
            message += record.update_entities()
            _logger.warning(f"Finalizada actualización de entidades BCRA para el registro ID {record.id} - {record.name}")
        
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('BCRA'),
                'message': message,
                'type': 'success',
                'sticky': False,
            }
        }

    def update_entities(self):
        try:
            response = requests.get(
                self.GET_ENTITIES,
                timeout=30,
                headers={
                    'Accept': 'application/json',
                    'User-Agent': 'Odoo15-SEBIGUS/1.0',
                }
            )
            response.raise_for_status()
            _logger.warning(f"Respuesta de BCRA: {response.status_code} - {response.text}")
        except requests.exceptions.Timeout:
            raise UserError(_("Tiempo de espera agotado consultando BCRA."))

        except requests.exceptions.RequestException as e:
            _logger.exception("Error consultando entidades BCRA")
            raise UserError(_("Error consultando entidades BCRA:\n%s") % str(e))

        try:
            data = response.json()
            _logger.warning(f"Datos parseados de BCRA: {data}")
        except ValueError:
            raise UserError(_("La respuesta de BCRA no es un JSON válido."))

        if data.get('status') != 200:
            raise UserError(_("BCRA respondió con error:\n%s") % data)

        results = data.get('results') or []

        if not isinstance(results, list):
            raise UserError(_("Formato inválido recibido desde BCRA. Se esperaba una lista en 'results'."))
        _logger.warning(f"Cantidad de entidades recibidas de BCRA: {len(results)}")
        created_count = 0
        updated_count = 0
        skipped_count = 0

        Entity = self.env['entities.bcra.gob.ar'].sudo()

        for item in results:
            codigo = item.get('codigoEntidad')
            denominacion = (item.get('denominacion') or '').strip()

            if codigo is None or not denominacion:
                skipped_count += 1
                continue

            # Guarda 11 como 011, 14 como 014, etc.
            code_entity = str(codigo).strip().zfill(3)
            existing_entity = Entity.search([('code_entity', '=', code_entity)], limit=1)

            vals = {
                'name': denominacion,
                'code_entity': code_entity,
                'active': True,
            }

            if existing_entity:
                existing_entity.write({'name': denominacion, 'active': True})
                updated_count += 1
            else:
                Entity.create(vals)
                created_count += 1
            _logger.warning(f"Procesada entidad BCRA - Código: {code_entity}, Denominación: {denominacion}, Creada: {not existing_entity}, Actualizada: {bool(existing_entity)}")
        message = _("Entidades BCRA actualizadas. %d creadas, %d actualizadas, %d omitidas por datos incompletos.") % (created_count, updated_count, skipped_count)
        _logger.info(message)
        return message
        
        

class CheckBcraGobArLine(models.Model):
    _name = 'check.bcra.gob.ar.line'
    _description = 'Detalle de Cheques rechazados y abonados para requerimiento BCRA.gob.ar'
    
    req_bcra_id = fields.Many2one('req.bcra.gob.ar', string='Reporte BCRA.gob.ar')
    partner_id = fields.Many2one('res.partner', string='Cliente/Proveedor')
    currency_id = fields.Many2one('res.currency', string='Moneda')
    nro_check = fields.Char(string='Número de Cheque')
    date = fields.Date(string='Fecha')
    amount = fields.Monetary(string='Monto', currency_field='currency_id')
    causal = fields.Char(string='Causal')
    date_paid = fields.Date(string='Fecha de Abono')
    date_paid_multa = fields.Date(string='Fecha de Abono de Multa')
    revision = fields.Char(string='Revisión')
    pr_jud = fields.Char(string='Pr/Jud')
    
    
class DebtorsBcraGobArLine(models.Model):
    _name = 'debtors.bcra.gob.ar.line'
    _description = 'Detalle de Deudores para requerimiento BCRA.gob.ar'
    
    req_bcra_id = fields.Many2one('req.bcra.gob.ar', string='Reporte BCRA.gob.ar')
    partner_id = fields.Many2one('res.partner', string='Deudor')
    currency_id = fields.Many2one('res.currency', string='Moneda')
    entity_id = fields.Many2one('entities.bcra.gob.ar', string='Entidad')
    period = fields.Char(string='Período')
    date = fields.Date(string='Fecha')
    situation = fields.Char(string='Situación')
    amount = fields.Monetary(string='Monto', currency_field='currency_id')
    day_overdue = fields.Integer(string='Días de atraso')
    observations = fields.Char(string='Observaciones')
    