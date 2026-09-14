# -*- coding: utf-8 -*-

from collections import Counter

from odoo import _, fields, models
from odoo.exceptions import UserError
from odoo.osv import expression

from ..models.constants import ASSET_LOCATIONS, ASSET_STORAGE_TYPES


class ItAssetBatchCreate(models.TransientModel):
    _name = 'it.asset.batch.create'
    _description = 'Alta masiva de equipos'

    catalog_id = fields.Many2one(
        'it.catalog',
        string='Catálogo',
        required=True,
        domain=[('requires_asset', '=', True)]
    )

    asset_names = fields.Text(
        string='Etiquetas',
        required=True,
        help='Una por línea, por ejemplo el hostname de cada equipo. Se crea '
             'un equipo por línea y no puede haber dos con la misma.'
    )

    serial_numbers = fields.Text(
        string='Números de serie',
        help='Opcional. Si se completa, tiene que tener una línea por cada '
             'etiqueta, en el mismo orden.'
    )

    location = fields.Selection(
        ASSET_LOCATIONS,
        string='Sede'
    )

    purchase_date = fields.Date(
        string='Fecha de compra',
        default=fields.Date.context_today
    )

    cost = fields.Float(
        string='Costo unitario'
    )

    warranty_end = fields.Date(
        string='Fin de garantía'
    )

    # --- Ficha técnica, igual para todo el lote -------------------------
    # Un lote de diez notebooks viene con el mismo procesador y el mismo
    # disco: cargarlo acá una vez evita entrar a las diez fichas después. Si
    # el lote viene mezclado, se deja vacío.
    #
    # La MAC no está a propósito: es distinta en cada unidad y copiarla en
    # todo el lote sería cargar diez veces un dato falso.
    device_type = fields.Selection(
        related='catalog_id.device_type',
        string='Clase de aparato'
    )

    has_tech_specs = fields.Boolean(
        related='catalog_id.has_tech_specs'
    )

    cpu = fields.Char(
        string='Procesador'
    )

    ram_gb = fields.Integer(
        string='Memoria RAM (GB)'
    )

    storage_type = fields.Selection(
        ASSET_STORAGE_TYPES,
        string='Tipo de disco'
    )

    storage_gb = fields.Integer(
        string='Almacenamiento (GB)'
    )

    gpu = fields.Char(
        string='Placa de video'
    )

    screen_size = fields.Float(
        string='Pantalla (pulgadas)',
        digits=(3, 1)
    )

    resolution = fields.Char(
        string='Resolución'
    )

    operating_system = fields.Char(
        string='Sistema operativo'
    )

    battery = fields.Char(
        string='Batería'
    )

    state = fields.Selection([
        ('draft', 'Sin preparar'),
        ('available', 'Disponible'),
        ('maintenance', 'En mantenimiento'),
    ], string='¿En qué estado quedan?', default='available', required=True,
        help='«Sin preparar» si llegaron pero todavía hay que configurarlos: '
             'no van a aparecer como libres para entregar.')

    def _split_lines(self, text):
        return [line.strip() for line in (text or '').splitlines() if line.strip()]

    def _parsed_names(self):
        self.ensure_one()

        names = self._split_lines(self.asset_names)

        if not names:
            raise UserError(_('Escribí al menos una etiqueta, una por línea.'))

        # Sin distinguir mayúsculas: «pc-01» y «PC-01» tienen que chocar
        # igual que en el modelo, o el alta pasaría lo que el formulario
        # normal ya no deja pasar.
        counts = Counter(name.lower() for name in names)
        duplicated = {name for name in names if counts[name.lower()] > 1}

        if duplicated:
            raise UserError(_(
                'Hay etiquetas repetidas en la lista: %s'
            ) % ', '.join(sorted(duplicated)))

        existing = self.env['it.asset'].search(
            expression.OR([[('name', '=ilike', name)] for name in names])
        )

        if existing:
            raise UserError(_(
                'Ya existe un equipo con estas etiquetas: %s'
            ) % ', '.join(existing.mapped('name')))

        return names

    def _parsed_serials(self, expected_count):
        self.ensure_one()

        serials = self._split_lines(self.serial_numbers)

        if not serials:
            return [False] * expected_count

        if len(serials) != expected_count:
            raise UserError(_(
                'Cargaste %(labels)s etiquetas y %(serials)s números de '
                'serie: tienen que ser la misma cantidad, uno por línea y '
                'en el mismo orden.'
            ) % {'labels': expected_count, 'serials': len(serials)})

        duplicated = {s for s in serials if serials.count(s) > 1}
        if duplicated:
            raise UserError(_(
                'Hay números de serie repetidos en la lista: %s'
            ) % ', '.join(sorted(duplicated)))

        existing = self.env['it.asset'].search([
            ('serial_number', 'in', serials)
        ])
        if existing:
            raise UserError(_(
                'Estos números de serie ya están cargados: %s'
            ) % ', '.join(existing.mapped('serial_number')))

        return serials

    def action_create(self):
        self.ensure_one()

        names = self._parsed_names()
        serials = self._parsed_serials(len(names))

        common = {
            'catalog_id': self.catalog_id.id,
            'location': self.location,
            'purchase_date': self.purchase_date,
            'cost': self.cost,
            'warranty_end': self.warranty_end,
            'state': self.state,
            'cpu': self.cpu,
            'ram_gb': self.ram_gb,
            'storage_type': self.storage_type,
            'storage_gb': self.storage_gb,
            'gpu': self.gpu,
            'screen_size': self.screen_size,
            'resolution': self.resolution,
            'operating_system': self.operating_system,
            'battery': self.battery,
        }

        vals_list = [
            dict(common, name=name, serial_number=serial)
            for name, serial in zip(names, serials)
        ]

        assets = self.env['it.asset'].create(vals_list)

        return {
            'type': 'ir.actions.act_window',
            'name': _('Equipos dados de alta'),
            'res_model': 'it.asset',
            'view_mode': 'list,kanban,form',
            'domain': [('id', 'in', assets.ids)],
        }
