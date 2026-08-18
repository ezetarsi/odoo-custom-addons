# -*- coding: utf-8 -*-

import re

from odoo import _, api, fields, models


class ItTeam(models.Model):
    _name = 'it.team'
    _description = 'Grupo de soporte IT'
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

    # Alias opcional a propósito. mail.alias.mixin usaría _inherits y volvería
    # alias_id obligatorio, lo que rompe la actualización sobre equipos que ya
    # existen y obliga a que todo equipo tenga casilla aunque no la use.
    alias_id = fields.Many2one(
        'mail.alias',
        string='Alias de correo',
        ondelete='restrict',
        copy=False,
        readonly=True
    )

    alias_name = fields.Char(
        related='alias_id.alias_name',
        string='Dirección',
        readonly=False
    )

    alias_domain = fields.Char(
        string='Dominio de correo',
        compute='_compute_alias_domain'
    )

    alias_email = fields.Char(
        string='Casilla del grupo',
        compute='_compute_alias_domain'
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

    @api.depends('alias_name')
    def _compute_alias_domain(self):
        domain = self.env['ir.config_parameter'].sudo().get_param(
            'mail.catchall.domain'
        )

        for team in self:
            team.alias_domain = domain
            team.alias_email = (
                '%s@%s' % (team.alias_name, domain)
                if team.alias_name and domain else False
            )

    def _default_alias_name(self):
        self.ensure_one()

        slug = re.sub(r'[^a-z0-9]+', '-', (self.name or 'it').lower()).strip('-')
        return slug or 'it'

    def action_setup_alias(self):
        """Crea la casilla del equipo: un correo entrante se vuelve ticket.

        Es lo que hace que la gente use la mesa de ayuda en lugar de mandar
        un WhatsApp que no queda registrado en ningún lado.
        """
        Alias = self.env['mail.alias'].sudo()
        model_id = self.env['ir.model']._get('it.ticket').id

        for team in self:
            if team.alias_id:
                continue

            team.alias_id = Alias.create({
                'alias_name': team._default_alias_name(),
                'alias_model_id': model_id,
                'alias_defaults': str({'team_id': team.id}),
            })

        return True

    def unlink(self):
        aliases = self.mapped('alias_id')
        result = super().unlink()
        aliases.sudo().unlink()
        return result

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
