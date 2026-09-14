# -*- coding: utf-8 -*-

from odoo import _, api, fields, models

from .constants import ASSET_LOCATIONS

LIVE_STATES = ('reserved', 'active')


class ItArea(models.Model):
    """Un área de trabajo que puede tener equipamiento a su nombre.

    Una impresora de Logística no es de nadie en particular: es del área.
    Si se la asignáramos a una persona, el día que esa persona se va queda
    figurando que se llevó la impresora.
    """

    _name = 'it.area'
    _description = 'Área de trabajo IT'
    _order = 'sequence, name'

    name = fields.Char(
        string='Nombre',
        required=True,
        help='Ej: Logística, Administración, Recepción.'
    )

    sequence = fields.Integer(
        string='Secuencia',
        default=10
    )

    location = fields.Selection(
        ASSET_LOCATIONS,
        string='Sede',
        help='Dónde funciona el área.'
    )

    responsible_id = fields.Many2one(
        'hr.employee',
        string='Referente',
        help='A quién buscar cuando hay que entrar al área o retirar algo. '
             'No es el dueño del equipamiento: eso es del área.'
    )

    notes = fields.Text(
        string='Notas'
    )

    active = fields.Boolean(
        string='Activo',
        default=True
    )

    assignment_ids = fields.One2many(
        'it.assignment',
        'area_id',
        string='Equipamiento asignado'
    )

    assignment_count = fields.Integer(
        string='Equipamiento a su nombre',
        compute='_compute_assignment_count'
    )

    # v19: reemplaza a _sql_constraints. El atributo se llama _name_unique
    # para que la restricción en la base siga siendo it_area_name_unique.
    _name_unique = models.Constraint(
        'unique(name)',
        'Ya existe un área con ese nombre.',
    )

    @api.depends('assignment_ids.state')
    def _compute_assignment_count(self):
        for area in self:
            area.assignment_count = len(
                area.assignment_ids.filtered(
                    lambda a: a.state in LIVE_STATES
                )
            )

    @api.depends('name', 'location')
    def _compute_display_name(self):
        """«Logística · LAVALLE»: la sede desambigua áreas homónimas."""
        locations = dict(ASSET_LOCATIONS)

        for area in self:
            name = area.name or ''

            if area.location:
                name = '%s · %s' % (name, locations.get(area.location, ''))

            area.display_name = name

    def action_open_assignments(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Equipamiento de %s') % self.name,
            'res_model': 'it.assignment',
            'view_mode': 'list,kanban,form',
            'domain': [('area_id', '=', self.id)],
            'context': {
                'default_area_id': self.id,
                'default_assigned_to': 'area',
                'search_default_live_assignments': 1,
            },
        }
