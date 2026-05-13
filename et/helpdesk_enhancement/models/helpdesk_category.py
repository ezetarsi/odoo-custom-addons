from odoo import models, fields


class HelpdeskCategory(models.Model):
    _name = 'helpdesk.category'
    _description = 'Categoría Helpdesk'
    _order = 'name'

    name = fields.Char(
        string='Nombre',
        required=True
    )

    parent_id = fields.Many2one(
        'helpdesk.category',
        string='Categoría padre'
    )

    child_ids = fields.One2many(
        'helpdesk.category',
        'parent_id',
        string='Subcategorías'
    )

    active = fields.Boolean(
        default=True
    )