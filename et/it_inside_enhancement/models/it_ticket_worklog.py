# -*- coding: utf-8 -*-

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class ItTicketWorklog(models.Model):
    _name = 'it.ticket.worklog'
    _description = 'Trabajo registrado en un ticket IT'
    _order = 'date desc, id desc'

    ticket_id = fields.Many2one(
        'it.ticket',
        string='Ticket',
        required=True,
        ondelete='cascade',
        index=True
    )

    name = fields.Char(
        string='Qué se hizo',
        required=True
    )

    user_id = fields.Many2one(
        'res.users',
        string='Técnico',
        required=True,
        default=lambda self: self.env.user,
        index=True
    )

    date = fields.Date(
        string='Fecha',
        required=True,
        default=fields.Date.context_today
    )

    hours = fields.Float(
        string='Horas',
        required=True,
        default=0.5
    )

    team_id = fields.Many2one(
        related='ticket_id.team_id',
        string='Grupo de soporte',
        store=True
    )

    @api.constrains('hours')
    def _check_hours(self):
        for log in self:
            if log.hours <= 0:
                raise ValidationError(
                    _('Las horas registradas deben ser mayores a cero.')
                )
