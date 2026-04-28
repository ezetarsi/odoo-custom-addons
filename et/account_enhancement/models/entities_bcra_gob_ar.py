import logging
import requests
import re
from odoo import api, fields, models, _
from odoo.exceptions import UserError
from calendar import monthrange
_logger = logging.getLogger(__name__)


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