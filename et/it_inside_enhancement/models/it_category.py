from odoo import models, fields


class ItCategory(models.Model):
    _name = 'it.category'
    _description = 'Categoría IT'
    _order = 'name'

    name = fields.Char(
        string='Nombre',
        required=True
    )

    parent_id = fields.Many2one(
        'it.category',
        string='Categoría padre'
    )

    child_ids = fields.One2many(
        'it.category',
        'parent_id',
        string='Subcategorías'
    )

    active = fields.Boolean(
        default=True
    )