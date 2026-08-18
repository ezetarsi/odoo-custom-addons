# -*- coding: utf-8 -*-

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from .constants import TICKET_PRIORITY, TICKET_TYPE


class ItSla(models.Model):
    _name = 'it.sla'
    _description = 'Política de SLA IT'
    _order = 'team_id, priority desc, id'

    name = fields.Char(
        string='Nombre',
        required=True,
        translate=True
    )

    active = fields.Boolean(
        string='Activo',
        default=True
    )

    team_id = fields.Many2one(
        'it.team',
        string='Grupo de soporte',
        help='Si se deja vacío, la política aplica a todos los equipos.'
    )

    priority = fields.Selection(
        TICKET_PRIORITY,
        string='Prioridad',
        required=True,
        default='1'
    )

    ticket_type = fields.Selection(
        TICKET_TYPE,
        string='Tipo de ticket',
        help='Si se deja vacío, la política aplica a todos los tipos.'
    )

    time_to_assign = fields.Float(
        string='Primera respuesta (h)',
        help='Horas para que el ticket quede tomado por un responsable.'
    )

    time_to_close = fields.Float(
        string='Resolución (h)',
        required=True,
        default=24.0,
        help='Horas para que el ticket quede resuelto.'
    )

    use_calendar = fields.Boolean(
        string='Contar en horas hábiles',
        default=True,
        help='Si está activo, el plazo se proyecta sobre el calendario laboral '
             'y no cuenta noches ni fines de semana. Para prioridad Urgente '
             'normalmente conviene desactivarlo.'
    )

    calendar_id = fields.Many2one(
        'resource.calendar',
        string='Calendario',
        help='Si se deja vacío se usa el del equipo, y en su defecto el de la '
             'compañía.'
    )

    @api.constrains('time_to_assign', 'time_to_close')
    def _check_times(self):
        for sla in self:
            if sla.time_to_close <= 0:
                raise ValidationError(
                    _('El plazo de resolución debe ser mayor a cero.')
                )
            if sla.time_to_assign and sla.time_to_assign > sla.time_to_close:
                raise ValidationError(
                    _('La primera respuesta no puede tardar más que la '
                      'resolución completa.')
                )

    @api.model
    def _find_for_ticket(self, ticket):
        """Devuelve la política más específica que aplica a un ticket.

        Prioriza, en este orden: equipo y tipo exactos, equipo con tipo
        genérico, tipo exacto sin equipo, y por último la política genérica.
        """
        if not ticket.priority:
            return self.browse()

        candidates = self.search([
            ('priority', '=', ticket.priority),
            '|', ('team_id', '=', ticket.team_id.id), ('team_id', '=', False),
            '|', ('ticket_type', '=', ticket.type), ('ticket_type', '=', False),
        ])

        if not candidates:
            return self.browse()

        def specificity(sla):
            return (bool(sla.team_id), bool(sla.ticket_type))

        return max(candidates, key=specificity)
