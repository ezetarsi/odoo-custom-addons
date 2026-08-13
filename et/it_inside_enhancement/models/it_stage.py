# -*- coding: utf-8 -*-

from odoo import api, fields, models

from .constants import CLOSED_STAGE_TYPES, STAGE_TYPES


class ItStage(models.Model):
    _name = 'it.stage'
    _description = 'Etapa de Ticket IT'
    _order = 'sequence, id'

    name = fields.Char(
        string='Nombre',
        required=True,
        translate=True
    )

    sequence = fields.Integer(
        string='Secuencia',
        default=10
    )

    description = fields.Text(
        string='Descripción',
        translate=True,
        help='Se muestra como ayuda al pasar el mouse por la columna del kanban.'
    )

    fold = fields.Boolean(
        string='Plegado en Kanban'
    )

    stage_type = fields.Selection(
        STAGE_TYPES,
        string='Tipo de etapa',
        required=True,
        default='in_progress',
        help='Define cómo se comporta la etapa: si el reloj de SLA corre, se '
             'pausa o se detiene, y si el ticket cuenta como cerrado.'
    )

    stops_sla = fields.Boolean(
        string='Pausa el SLA',
        compute='_compute_stage_behaviour',
        store=True,
        readonly=False,
        help='El tiempo que el ticket pasa en esta etapa no cuenta contra el '
             'plazo de resolución. Típico de «Esperando al usuario».'
    )

    requires_resolution = fields.Boolean(
        string='Exige resolución',
        compute='_compute_stage_behaviour',
        store=True,
        readonly=False,
        help='No se puede mover un ticket a esta etapa sin completar el tipo '
             'de resolución.'
    )

    requires_assignee = fields.Boolean(
        string='Exige responsable',
        compute='_compute_stage_behaviour',
        store=True,
        readonly=False,
        help='No se puede mover un ticket a esta etapa sin un responsable '
             'asignado.'
    )

    is_closed = fields.Boolean(
        string='Cuenta como cerrado',
        compute='_compute_is_closed',
        store=True
    )

    next_stage_ids = fields.Many2many(
        'it.stage',
        'it_stage_transition_rel',
        'from_stage_id',
        'to_stage_id',
        string='Puede pasar a',
        help='Transiciones permitidas desde esta etapa. Si se deja vacío, no '
             'se valida el salto y se puede mover a cualquier etapa.'
    )

    active = fields.Boolean(
        string='Activo',
        default=True
    )

    @api.depends('stage_type')
    def _compute_stage_behaviour(self):
        for stage in self:
            stage.stops_sla = stage.stage_type == 'waiting'
            stage.requires_resolution = stage.stage_type in CLOSED_STAGE_TYPES
            stage.requires_assignee = stage.stage_type == 'in_progress'

    @api.depends('stage_type')
    def _compute_is_closed(self):
        for stage in self:
            stage.is_closed = stage.stage_type in CLOSED_STAGE_TYPES
