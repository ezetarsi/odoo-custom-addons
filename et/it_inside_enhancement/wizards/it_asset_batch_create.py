# -*- coding: utf-8 -*-

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class ItAssetBatchCreate(models.TransientModel):
    _name = 'it.asset.batch.create'
    _description = 'Alta masiva de equipos'

    catalog_id = fields.Many2one(
        'it.catalog',
        string='Catálogo',
        required=True,
        domain=[('requires_asset', '=', True)]
    )

    quantity = fields.Integer(
        string='Cantidad',
        default=1,
        help='Se ignora si se cargan números de serie: en ese caso se crea '
             'un equipo por cada línea.'
    )

    serial_numbers = fields.Text(
        string='Números de serie',
        help='Uno por línea. Dejalo vacío para dar de alta equipos sin serie.'
    )

    location = fields.Char(
        string='Ubicación'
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

    state = fields.Selection([
        ('draft', 'Sin preparar'),
        ('available', 'Disponible'),
        ('maintenance', 'En mantenimiento'),
    ], string='¿En qué estado quedan?', default='available', required=True,
        help='«Sin preparar» si llegaron pero todavía hay que configurarlos: '
             'no van a aparecer como libres para entregar.')

    def _parsed_serials(self):
        self.ensure_one()

        if not self.serial_numbers:
            return []

        serials = [
            line.strip() for line in self.serial_numbers.splitlines()
            if line.strip()
        ]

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

        serials = self._parsed_serials()
        count = len(serials) if serials else self.quantity

        if count < 1:
            raise UserError(_(
                'Indicá una cantidad o cargá al menos un número de serie.'
            ))

        common = {
            'catalog_id': self.catalog_id.id,
            'location': self.location,
            'purchase_date': self.purchase_date,
            'cost': self.cost,
            'warranty_end': self.warranty_end,
            'state': self.state,
        }

        vals_list = [
            dict(common, serial_number=serials[index] if serials else False)
            for index in range(count)
        ]

        assets = self.env['it.asset'].create(vals_list)

        return {
            'type': 'ir.actions.act_window',
            'name': _('Unidades dadas de alta'),
            'res_model': 'it.asset',
            'view_mode': 'tree,kanban,form',
            'domain': [('id', 'in', assets.ids)],
        }
