# -*- coding: utf-8 -*-

import logging

from odoo import _, api, fields, models

from .constants import DELIVERY_NOTICE_TEAM_CODE

_logger = logging.getLogger(__name__)


class ItTeam(models.Model):
    _name = 'it.team'
    _description = 'Grupo de soporte IT'
    _order = 'sequence, name'

    name = fields.Char(
        string='Nombre',
        required=True,
        translate=True
    )

    code = fields.Char(
        string='Código',
        copy=False,
        index=True,
        help='Identificador corto del grupo, para nombrarlo en informes, '
             'referencias y planillas sin escribir el nombre completo. '
             'Ej: N1, INFRA, REDES.'
    )

    sequence = fields.Integer(
        string='Secuencia',
        default=10
    )

    active = fields.Boolean(
        string='Activo',
        default=True
    )

    leader_id = fields.Many2one(
        'res.users',
        string='Responsable del grupo',
        domain=lambda self: self._domain_it_agents()
    )

    member_ids = fields.Many2many(
        'res.users',
        'it_team_res_users_rel',
        'team_id',
        'user_id',
        string='Integrantes'
    )

    daily_target = fields.Integer(
        string='Objetivo diario de cierres',
        default=1,
        help='Cuántos tickets se espera que cierre cada técnico por día. '
             'Se muestra en el panel como referencia.'
    )

    sla_target_rate = fields.Float(
        string='Objetivo de cumplimiento de SLA (%)',
        default=85.0,
        help='Porcentaje de tickets que deberían cerrarse dentro del plazo.'
    )

    calendar_id = fields.Many2one(
        'resource.calendar',
        string='Horario de atención',
        help='Calendario laboral con el que se calculan los plazos de SLA. '
             'Si se deja vacío se usa el de la compañía.'
    )

    category_ids = fields.One2many(
        'it.category',
        'team_id',
        string='Categorías que atiende',
        help='Los tickets creados con estas categorías se rutean a este grupo.'
    )

    sla_ids = fields.One2many(
        'it.sla',
        'team_id',
        string='Políticas de SLA'
    )

    notify_members_on_new = fields.Boolean(
        string='Avisar por correo al entrar un ticket',
        default=True,
        help='Cuando entra un ticket sin responsable, se le manda un correo a '
             'los integrantes del grupo con un botón para abrirlo y tomarlo. '
             'Es un aviso puntual: no los deja siguiendo el ticket ni les '
             'llegan los mensajes posteriores.'
    )

    ticket_ids = fields.One2many(
        'it.ticket',
        'team_id',
        string='Tickets'
    )

    open_ticket_count = fields.Integer(
        string='Tickets abiertos',
        compute='_compute_ticket_counts'
    )

    breached_ticket_count = fields.Integer(
        string='SLA vencidos',
        compute='_compute_ticket_counts'
    )

    def init(self):
        """El grupo que trae el módulo toma el código con el que se lo busca.

        El registro de datos es noupdate=1, así que en una base que ya lo
        tiene creado el código nuevo del XML no se aplica solo. Sin código,
        el aviso de entrega no encuentra a quién mandarle el correo.
        """
        team = self.env.ref(
            'it_inside_enhancement.team_it_support', raise_if_not_found=False
        )

        if team and not team.code:
            team.sudo().code = DELIVERY_NOTICE_TEAM_CODE

            _logger.info(
                'it.team: al grupo «%s» se le puso el código %s para los '
                'avisos de entrega.', team.name, DELIVERY_NOTICE_TEAM_CODE,
            )

    def _domain_it_agents(self):
        """Restringe a técnicos de IT, tolerando que el grupo aún no exista.

        Durante la primera instalación este dominio puede evaluarse antes de
        que se cargue security/it_security.xml.
        """
        group = self.env.ref(
            'it_inside_enhancement.group_it_agent', raise_if_not_found=False
        )
        # v19: all_group_ids y no group_ids. group_ids ahora guarda solo los
        # grupos asignados a mano, así que el responsable (que implica al
        # técnico) quedaría afuera del desplegable.
        return [('all_group_ids', 'in', group.ids)] if group else []

    @api.depends('ticket_ids.stage_id', 'ticket_ids.sla_status')
    def _compute_ticket_counts(self):
        Ticket = self.env['it.ticket']
        # Los registros nuevos todavía no tienen id real: no se pueden consultar.
        base = [
            ('team_id', 'in', [i for i in self.ids if isinstance(i, int)]),
            ('is_closed', '=', False),
        ]

        open_map = {
            team.id: count
            for team, count in Ticket._read_group(base, ['team_id'], ['__count'])
        }
        breached_map = {
            team.id: count
            for team, count in Ticket._read_group(
                base + [('sla_status', '=', 'breached')],
                ['team_id'], ['__count'],
            )
        }

        for team in self:
            team.open_ticket_count = open_map.get(team.id, 0)
            team.breached_ticket_count = breached_map.get(team.id, 0)

    def notification_partners(self, exclude_users=None):
        """A quién se le avisa que entró un ticket de este grupo.

        Integrantes más el responsable. `exclude_users` saca a quien no
        necesita el aviso: quien pidió el ticket y quien ya lo tiene asignado.
        """
        self.ensure_one()

        users = self.member_ids | self.leader_id

        if exclude_users:
            users -= exclude_users

        return users.partner_id.filtered('email')

    def action_open_tickets(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Tickets de %s') % self.name,
            'res_model': 'it.ticket',
            'view_mode': 'kanban,list,form,pivot,graph',
            'domain': [('team_id', '=', self.id)],
            'context': {
                'default_team_id': self.id,
                'search_default_open_tickets': 1,
            },
        }
