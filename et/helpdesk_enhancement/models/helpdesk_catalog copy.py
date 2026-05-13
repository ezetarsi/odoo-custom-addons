from odoo import models, fields, api, _


class HelpdeskEnhancementCatalog(models.Model):
    _name = 'helpdesk.enhancement.catalog'
    _description = 'Catálogo Helpdesk Producto / Servicio'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'name'

    name = fields.Char(
        string='Nombre',
        required=True,
        tracking=True
    )

    code = fields.Char(
        string='Código Interno',
        tracking=True
    )

    type = fields.Selection([
        ('product', 'Producto físico'),
        ('service', 'Servicio'),
        ('license', 'Licencia'),
        ('access', 'Acceso'),
        ('other', 'Otro'),
    ], string='Tipo', required=True, default='product', tracking=True)

    category_id = fields.Many2one(
        'helpdesk.enhancement.category',
        string='Categoría',
        tracking=True
    )

    description = fields.Text(
        string='Descripción'
    )

    brand = fields.Char(
        string='Marca'
    )

    model = fields.Char(
        string='Modelo'
    )

    requires_asset = fields.Boolean(
        string='Requiere unidad física',
        default=True,
        help='Si está activo, se debe asignar una unidad física específica.'
    )

    active = fields.Boolean(
        string='Activo',
        default=True
    )

    asset_ids = fields.One2many(
        'helpdesk.enhancement.asset',
        'catalog_id',
        string='Unidades físicas'
    )

    assignment_ids = fields.One2many(
        'helpdesk.enhancement.assignment',
        'catalog_id',
        string='Asignaciones'
    )

    asset_count = fields.Integer(
        string='Unidades',
        compute='_compute_counts'
    )

    available_count = fields.Integer(
        string='Disponibles',
        compute='_compute_counts'
    )

    assigned_count = fields.Integer(
        string='Asignadas',
        compute='_compute_counts'
    )

    assignment_count = fields.Integer(
        string='Asignaciones',
        compute='_compute_counts'
    )

    @api.onchange('type')
    def _onchange_type(self):
        for record in self:
            if record.type in ('service', 'access'):
                record.requires_asset = False
            elif record.type in ('product', 'license'):
                record.requires_asset = True

    def _compute_counts(self):
        for record in self:
            assets = record.asset_ids
            assignments = record.assignment_ids.filtered(lambda x: x.state == 'active')

            record.asset_count = len(assets)
            record.available_count = len(assets.filtered(lambda x: x.state == 'available'))
            record.assigned_count = len(assets.filtered(lambda x: x.state == 'assigned'))
            record.assignment_count = len(assignments)