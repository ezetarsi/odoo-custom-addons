# -*- coding: utf-8 -*-

from odoo import _, api, fields, models


class ItTeam(models.Model):
    _name = 'it.team'
    _description = 'Equipo IT'
    _order = 'sequence, name'

    name = fields.Char(
        string='Nombre',
        required=True,
        translate=True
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
        string='Responsable del equipo',
        domain=lambda self: self._domain_it_agents()
    )

    member_ids = fields.Many2many(
        'res.users',
        'it_team_res_users_rel',
        'team_id',
        'user_id',
        string='Integrantes'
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
        help='Los tickets creados con estas categorías se rutean a este equipo.'
    )

    sla_ids = fields.One2many(
        'it.sla',
        'team_id',
        string='Políticas de SLA'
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

    def _domain_it_agents(self):
        """Restringe a técnicos de IT, tolerando que el grupo aún no exista.

        Durante la primera instalación este dominio puede evaluarse antes de
        que se cargue security/it_security.xml.
        """
        group = self.env.ref(
            'it_inside_enhancement.group_it_agent', raise_if_not_found=False
        )
        return [('groups_id', 'in', group.ids)] if group else []

    @api.depends('ticket_ids.stage_id', 'ticket_ids.sla_status')
    def _compute_ticket_counts(self):
        open_data = self.env['it.ticket'].read_group(
            [('team_id', 'in', self.ids), ('is_closed', '=', False)],
            ['team_id'], ['team_id']
        )
        breached_data = self.env['it.ticket'].read_group(
            [('team_id', 'in', self.ids), ('is_closed', '=', False),
             ('sla_status', '=', 'breached')],
            ['team_id'], ['team_id']
        )
        open_map = {d['team_id'][0]: d['team_id_count'] for d in open_data}
        breached_map = {d['team_id'][0]: d['team_id_count'] for d in breached_data}

        for team in self:
            team.open_ticket_count = open_map.get(team.id, 0)
            team.breached_ticket_count = breached_map.get(team.id, 0)

    def action_open_tickets(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Tickets de %s') % self.name,
            'res_model': 'it.ticket',
            'view_mode': 'kanban,tree,form,pivot,graph',
            'domain': [('team_id', '=', self.id)],
            'context': {
                'default_team_id': self.id,
                'search_default_open_tickets': 1,
            },
        }
