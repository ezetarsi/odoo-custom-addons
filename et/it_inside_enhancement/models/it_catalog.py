# -*- coding: utf-8 -*-

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.osv import expression

from .constants import CATALOG_TYPES, TYPES_REQUIRING_ASSET


class ItCatalog(models.Model):
    _name = 'it.catalog'
    _description = 'Catálogo IT — Producto / Servicio'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'name'

    name = fields.Char(
        string='Nombre',
        required=True,
        tracking=True
    )

    code = fields.Char(
        string='Código interno',
        tracking=True,
        index=True,
        help='Se muestra delante del nombre en todos los desplegables.'
    )

    image_128 = fields.Image(
        string='Imagen',
        max_width=128,
        max_height=128
    )

    type = fields.Selection(
        CATALOG_TYPES,
        string='Tipo',
        required=True,
        default='product',
        tracking=True
    )

    category_id = fields.Many2one(
        'it.category',
        string='Categoría',
        tracking=True
    )

    description = fields.Text(
        string='Descripción'
    )

    brand = fields.Char(
        string='Marca'
    )

    model_name = fields.Char(
        string='Modelo'
    )

    requires_asset = fields.Boolean(
        string='Requiere unidad física',
        compute='_compute_requires_asset',
        store=True,
        readonly=False,
        help='Si está activo, cada entrega consume una unidad física concreta '
             'con su número de serie. Se sugiere según el tipo, pero se puede '
             'forzar a mano.'
    )

    seats = fields.Integer(
        string='Puestos',
        default=0,
        help='Cantidad máxima de entregas simultáneas para conceptos sin '
             'unidad física, como licencias o accesos. Cero significa sin '
             'límite.'
    )

    seats_used = fields.Integer(
        string='Puestos usados',
        compute='_compute_counts',
        store=True
    )

    seats_free = fields.Integer(
        string='Puestos libres',
        compute='_compute_counts',
        store=True
    )

    cost = fields.Float(
        string='Costo de referencia',
        help='Valor orientativo para dimensionar lo entregado. No contable.'
    )

    warranty_months = fields.Integer(
        string='Garantía (meses)'
    )

    active = fields.Boolean(
        string='Activo',
        default=True
    )

    asset_ids = fields.One2many(
        'it.asset',
        'catalog_id',
        string='Unidades físicas'
    )

    assignment_ids = fields.One2many(
        'it.assignment',
        'catalog_id',
        string='Asignaciones'
    )

    # Almacenados a propósito: así se pueden filtrar, agrupar y ordenar. Un
    # compute sin store no se puede usar en un dominio de búsqueda.
    asset_count = fields.Integer(
        string='Unidades',
        compute='_compute_counts',
        store=True
    )

    available_count = fields.Integer(
        string='Disponibles',
        compute='_compute_counts',
        store=True
    )

    assigned_count = fields.Integer(
        string='Asignadas',
        compute='_compute_counts',
        store=True
    )

    assignment_count = fields.Integer(
        string='Asignaciones vivas',
        compute='_compute_counts',
        store=True
    )

    _sql_constraints = [
        (
            'code_unique',
            'unique(code)',
            'Ya existe otro producto o servicio con ese código interno.'
        ),
    ]

    @api.depends('type')
    def _compute_requires_asset(self):
        for record in self:
            record.requires_asset = record.type in TYPES_REQUIRING_ASSET

    @api.depends('asset_ids.is_available', 'asset_ids.current_assignment_id',
                 'assignment_ids.state', 'seats')
    def _compute_counts(self):
        Asset = self.env['it.asset']
        Assignment = self.env['it.assignment']

        # Los registros nuevos todavía no tienen id real: read_group no los
        # puede consultar, quedan en cero hasta que se guarden.
        stored_ids = [
            record.id for record in self if isinstance(record.id, int)
        ]

        base = [('catalog_id', 'in', stored_ids)]
        totals = self._read_group_map(Asset, base)
        available = self._read_group_map(
            Asset, base + [('is_available', '=', True)])
        assigned = self._read_group_map(
            Asset, base + [('current_assignment_id', '!=', False)])
        live = self._read_group_map(
            Assignment, base + [('state', 'in', ('reserved', 'active'))])

        for record in self:
            record.asset_count = totals.get(record.id, 0)
            record.available_count = available.get(record.id, 0)
            record.assigned_count = assigned.get(record.id, 0)
            record.assignment_count = live.get(record.id, 0)
            record.seats_used = live.get(record.id, 0)
            record.seats_free = (
                max(record.seats - record.seats_used, 0) if record.seats else 0
            )

    @api.model
    def _read_group_map(self, model, domain):
        """Agrupa por catalog_id y devuelve {catalog_id: cantidad}.

        En sudo a propósito: el stock disponible es la misma cifra para todos,
        y sin esto un empleado común vería solo sus propias unidades.
        """
        data = model.sudo().read_group(domain, ['catalog_id'], ['catalog_id'])
        return {
            row['catalog_id'][0]: row['catalog_id_count']
            for row in data if row['catalog_id']
        }

    @api.constrains('seats')
    def _check_seats(self):
        for record in self:
            if record.seats < 0:
                raise ValidationError(
                    _('La cantidad de puestos no puede ser negativa.')
                )

    def name_get(self):
        result = []
        for record in self:
            name = record.name
            if record.code:
                name = '[%s] %s' % (record.code, name)
            result.append((record.id, name))
        return result

    @api.model
    def _name_search(self, name, args=None, operator='ilike', limit=100,
                     name_get_uid=None):
        args = list(args or [])
        if name and operator in ('ilike', '=ilike', 'like', '=like', '='):
            domain = ['|', ('code', operator, name), ('name', operator, name)]
            args = expression.AND([domain, args])
            name = ''
        return super()._name_search(
            name, args, operator=operator, limit=limit,
            name_get_uid=name_get_uid
        )

    def action_open_assets(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Unidades de %s') % self.name,
            'res_model': 'it.asset',
            'view_mode': 'kanban,tree,form',
            'domain': [('catalog_id', '=', self.id)],
            'context': {'default_catalog_id': self.id},
        }

    def action_open_assignments(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Asignaciones de %s') % self.name,
            'res_model': 'it.assignment',
            'view_mode': 'tree,kanban,form',
            'domain': [('catalog_id', '=', self.id)],
            'context': {
                'default_catalog_id': self.id,
                'search_default_live_assignments': 1,
            },
        }
