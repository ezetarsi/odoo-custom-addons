# -*- coding: utf-8 -*-

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class ItCategory(models.Model):
    _name = 'it.category'
    _description = 'Categoría IT'
    _parent_name = 'parent_id'
    _parent_store = True
    _rec_name = 'complete_name'
    _order = 'complete_name'

    name = fields.Char(
        string='Nombre',
        required=True,
        translate=True
    )

    complete_name = fields.Char(
        string='Nombre completo',
        compute='_compute_complete_name',
        store=True
    )

    parent_id = fields.Many2one(
        'it.category',
        string='Categoría padre',
        index=True,
        ondelete='cascade'
    )

    parent_path = fields.Char(index=True)

    child_ids = fields.One2many(
        'it.category',
        'parent_id',
        string='Subcategorías'
    )

    team_id = fields.Many2one(
        'it.team',
        string='Grupo de soporte por defecto',
        help='Los tickets de esta categoría se rutean automáticamente a este grupo.'
    )

    active = fields.Boolean(
        string='Activo',
        default=True
    )

    @api.depends('name', 'parent_id.complete_name')
    def _compute_complete_name(self):
        for category in self:
            if category.parent_id:
                category.complete_name = '%s / %s' % (
                    category.parent_id.complete_name, category.name
                )
            else:
                category.complete_name = category.name

    @api.constrains('parent_id')
    def _check_category_recursion(self):
        if not self._check_recursion():
            raise ValidationError(
                _('No se puede crear una jerarquía recursiva de categorías.')
            )
