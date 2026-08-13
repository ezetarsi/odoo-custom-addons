# -*- coding: utf-8 -*-

from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .constants import (
    CLOSED_STAGE_TYPES,
    IMPACT_LEVELS,
    PRIORITY_MATRIX,
    TICKET_PRIORITY,
    TICKET_TYPE,
    URGENCY_LEVELS,
)

# Umbral de «en riesgo»: queda menos de este porcentaje del plazo.
AT_RISK_THRESHOLD = 0.25


class ItTicket(models.Model):
    _name = 'it.ticket'
    _description = 'Ticket IT'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'priority desc, date_deadline asc, id desc'

    # ------------------------------------------------------------------
    # Identidad
    # ------------------------------------------------------------------
    name = fields.Char(
        string='Número',
        required=True,
        copy=False,
        default=lambda self: _('Nuevo'),
        tracking=True
    )

    subject = fields.Char(
        string='Asunto',
        required=True,
        tracking=True
    )

    description = fields.Text(
        string='Descripción'
    )

    active = fields.Boolean(
        string='Activo',
        default=True
    )

    # ------------------------------------------------------------------
    # Partes
    # ------------------------------------------------------------------
    requester_user_id = fields.Many2one(
        'res.users',
        string='Usuario solicitante',
        default=lambda self: self.env.user,
        tracking=True,
        index=True
    )

    requester_employee_id = fields.Many2one(
        'hr.employee',
        string='Empleado solicitante',
        default=lambda self: self._default_employee(),
        tracking=True,
        index=True
    )

    team_id = fields.Many2one(
        'it.team',
        string='Equipo',
        compute='_compute_team_id',
        store=True,
        readonly=False,
        tracking=True,
        index=True
    )

    assigned_user_id = fields.Many2one(
        'res.users',
        string='Responsable',
        tracking=True,
        index=True
    )

    location = fields.Char(
        string='Ubicación',
        help='Dónde está el usuario. Cambia a quién le toca ir.'
    )

    # ------------------------------------------------------------------
    # Clasificación
    # ------------------------------------------------------------------
    type = fields.Selection(
        TICKET_TYPE,
        string='Tipo',
        required=True,
        default='incident',
        tracking=True
    )

    category_id = fields.Many2one(
        'it.category',
        string='Categoría',
        tracking=True,
        index=True
    )

    impact = fields.Selection(
        IMPACT_LEVELS,
        string='Impacto',
        default='low',
        required=True,
        tracking=True,
        help='A cuánta gente afecta.'
    )

    urgency = fields.Selection(
        URGENCY_LEVELS,
        string='Urgencia',
        default='low',
        required=True,
        tracking=True,
        help='Qué tan bloqueado está el solicitante.'
    )

    priority = fields.Selection(
        TICKET_PRIORITY,
        string='Prioridad',
        compute='_compute_priority',
        store=True,
        readonly=False,
        tracking=True,
        help='Sale de cruzar impacto con urgencia. Se puede forzar a mano.'
    )

    # ------------------------------------------------------------------
    # Estado
    # ------------------------------------------------------------------
    stage_id = fields.Many2one(
        'it.stage',
        string='Etapa',
        default=lambda self: self._default_stage(),
        group_expand='_read_group_stage_ids',
        tracking=True,
        index=True
    )

    stage_type = fields.Selection(
        related='stage_id.stage_type',
        string='Tipo de etapa',
        store=True
    )

    is_closed = fields.Boolean(
        related='stage_id.is_closed',
        string='Cerrado',
        store=True
    )

    kanban_state = fields.Selection([
        ('normal', 'En curso'),
        ('blocked', 'Trabado'),
        ('done', 'Listo para la siguiente etapa'),
    ], string='Semáforo', default='normal', required=True, tracking=True)

    # ------------------------------------------------------------------
    # Reloj
    # ------------------------------------------------------------------
    sla_id = fields.Many2one(
        'it.sla',
        string='Política de SLA',
        compute='_compute_sla_id',
        store=True,
        readonly=False
    )

    date_open = fields.Datetime(
        string='Primera atención',
        readonly=True,
        copy=False,
        help='Primera vez que el ticket entró en una etapa en curso.'
    )

    date_closed = fields.Datetime(
        string='Fecha de cierre',
        readonly=True,
        copy=False,
        tracking=True
    )

    date_deadline = fields.Datetime(
        string='Vence',
        compute='_compute_date_deadline',
        store=True,
        help='Calculado sobre el calendario laboral del equipo.'
    )

    sla_paused_hours = fields.Float(
        string='Horas en pausa',
        readonly=True,
        copy=False,
        help='Tiempo acumulado en etapas que pausan el SLA. Se suma al plazo.'
    )

    sla_pause_start = fields.Datetime(
        string='Pausa iniciada',
        readonly=True,
        copy=False
    )

    sla_status = fields.Selection([
        ('on_track', 'En plazo'),
        ('at_risk', 'En riesgo'),
        ('breached', 'Vencido'),
        ('met', 'Cumplido'),
        ('paused', 'En pausa'),
    ], string='Estado del SLA', compute='_compute_sla_status', store=True)

    sla_progress = fields.Float(
        string='Plazo consumido (%)',
        compute='_compute_sla_status',
        store=True
    )

    time_to_close = fields.Float(
        string='Horas hasta el cierre',
        compute='_compute_durations',
        store=True
    )

    # ------------------------------------------------------------------
    # Resolución
    # ------------------------------------------------------------------
    resolution_type = fields.Selection([
        ('solved', 'Resuelto'),
        ('workaround', 'Solución alternativa'),
        ('not_reproducible', 'No reproducible'),
        ('duplicate', 'Duplicado'),
        ('rejected', 'Rechazado'),
        ('by_design', 'Funciona como está previsto'),
    ], string='Tipo de resolución', copy=False, tracking=True)

    resolution = fields.Text(
        string='Resolución',
        copy=False
    )

    duplicate_of_id = fields.Many2one(
        'it.ticket',
        string='Duplicado de',
        copy=False
    )

    # ------------------------------------------------------------------
    # Relaciones entre tickets
    # ------------------------------------------------------------------
    parent_id = fields.Many2one(
        'it.ticket',
        string='Ticket padre',
        index=True,
        ondelete='cascade'
    )

    child_ids = fields.One2many(
        'it.ticket',
        'parent_id',
        string='Subtareas'
    )

    child_count = fields.Integer(
        string='Subtareas',
        compute='_compute_child_count'
    )

    related_ticket_ids = fields.Many2many(
        'it.ticket',
        'it_ticket_related_rel',
        'ticket_id',
        'related_id',
        string='Tickets relacionados'
    )

    # ------------------------------------------------------------------
    # Producto
    # ------------------------------------------------------------------
    catalog_id = fields.Many2one(
        'it.catalog',
        string='Producto / Servicio relacionado',
        tracking=True
    )

    asset_id = fields.Many2one(
        'it.asset',
        string='Equipo relacionado',
        tracking=True
    )

    line_ids = fields.One2many(
        'it.ticket.line',
        'ticket_id',
        string='Productos / Servicios solicitados'
    )

    assignment_ids = fields.One2many(
        'it.assignment',
        'ticket_id',
        string='Asignaciones generadas'
    )

    assignment_count = fields.Integer(
        string='Asignaciones',
        compute='_compute_assignment_count'
    )

    # ------------------------------------------------------------------
    # Trabajo
    # ------------------------------------------------------------------
    worklog_ids = fields.One2many(
        'it.ticket.worklog',
        'ticket_id',
        string='Trabajo registrado'
    )

    time_spent = fields.Float(
        string='Horas trabajadas',
        compute='_compute_time_spent',
        store=True
    )

    # ==================================================================
    # Valores por defecto
    # ==================================================================
    @api.model
    def _default_employee(self):
        return self.env['hr.employee'].sudo().search([
            ('user_id', '=', self.env.user.id)
        ], limit=1)

    @api.model
    def _default_stage(self):
        return self.env['it.stage'].search(
            [('stage_type', '=', 'new')], order='sequence, id', limit=1
        ) or self.env['it.stage'].search([], order='sequence, id', limit=1)

    @api.model
    def _read_group_stage_ids(self, stages, domain, order):
        """Muestra todas las etapas en el kanban, aunque estén vacías."""
        return stages.search([], order=order)

    # ==================================================================
    # Cálculos
    # ==================================================================
    @api.depends('impact', 'urgency')
    def _compute_priority(self):
        for ticket in self:
            ticket.priority = PRIORITY_MATRIX.get(
                (ticket.impact, ticket.urgency), '1'
            )

    @api.depends('category_id')
    def _compute_team_id(self):
        fallback = self.env['it.team'].search([], limit=1)
        for ticket in self:
            ticket.team_id = (
                ticket.category_id.team_id or ticket.team_id or fallback
            )

    @api.depends('priority', 'team_id', 'type')
    def _compute_sla_id(self):
        Sla = self.env['it.sla']
        for ticket in self:
            ticket.sla_id = Sla._find_for_ticket(ticket)

    def _plan_hours(self, hours, start):
        """Proyecta N horas desde una fecha, respetando el calendario laboral."""
        sla = self.sla_id

        if not sla.use_calendar:
            return start + timedelta(hours=hours)

        # sudo: el calendario laboral es configuración, y el solicitante común
        # no tiene por qué tener acceso de lectura sobre resource.calendar.
        calendar = (
            sla.calendar_id
            or self.team_id.calendar_id
            or self.env.company.resource_calendar_id
        ).sudo()

        if not calendar:
            return start + timedelta(hours=hours)

        return calendar.plan_hours(hours, start, compute_leaves=True)

    @api.depends('sla_id', 'sla_id.time_to_close', 'create_date',
                 'sla_paused_hours')
    def _compute_date_deadline(self):
        for ticket in self:
            if not ticket.sla_id or not ticket.create_date:
                ticket.date_deadline = False
                continue

            hours = ticket.sla_id.time_to_close + (ticket.sla_paused_hours or 0.0)
            ticket.date_deadline = ticket._plan_hours(hours, ticket.create_date)

    @api.depends('date_deadline', 'date_closed', 'is_closed', 'create_date',
                 'stage_id.stops_sla')
    def _compute_sla_status(self):
        now = fields.Datetime.now()

        for ticket in self:
            deadline = ticket.date_deadline

            if not deadline or not ticket.create_date:
                ticket.sla_status = False
                ticket.sla_progress = 0.0
                continue

            total = (deadline - ticket.create_date).total_seconds()
            reference = ticket.date_closed if ticket.is_closed else now
            elapsed = (reference - ticket.create_date).total_seconds()

            ticket.sla_progress = min(
                round(elapsed / total * 100.0, 1) if total > 0 else 100.0, 100.0
            )

            if ticket.is_closed:
                ticket.sla_status = (
                    'met' if ticket.date_closed and ticket.date_closed <= deadline
                    else 'breached'
                )
            elif ticket.stage_id.stops_sla:
                ticket.sla_status = 'paused'
            elif now > deadline:
                ticket.sla_status = 'breached'
            elif total > 0 and (deadline - now).total_seconds() / total < AT_RISK_THRESHOLD:
                ticket.sla_status = 'at_risk'
            else:
                ticket.sla_status = 'on_track'

    @api.depends('date_closed', 'create_date')
    def _compute_durations(self):
        for ticket in self:
            if ticket.date_closed and ticket.create_date:
                delta = ticket.date_closed - ticket.create_date
                ticket.time_to_close = delta.total_seconds() / 3600.0
            else:
                ticket.time_to_close = 0.0

    @api.depends('assignment_ids')
    def _compute_assignment_count(self):
        for ticket in self:
            ticket.assignment_count = len(ticket.assignment_ids)

    @api.depends('child_ids')
    def _compute_child_count(self):
        for ticket in self:
            ticket.child_count = len(ticket.child_ids)

    @api.depends('worklog_ids.hours')
    def _compute_time_spent(self):
        for ticket in self:
            ticket.time_spent = sum(ticket.worklog_ids.mapped('hours'))

    # ==================================================================
    # ORM
    # ==================================================================
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', _('Nuevo')) == _('Nuevo'):
                vals['name'] = self.env['ir.sequence'].next_by_code(
                    'it.ticket'
                ) or _('Nuevo')

        tickets = super().create(vals_list)

        for ticket in tickets:
            ticket._subscribe_parties()

        return tickets

    def write(self, vals):
        target_stage = None

        if vals.get('stage_id'):
            target_stage = self.env['it.stage'].browse(vals['stage_id'])
            for ticket in self:
                ticket._validate_transition(target_stage, vals)

        previous = {
            ticket.id: (ticket.stage_id, ticket.date_open) for ticket in self
        } if target_stage else {}

        result = super().write(vals)

        if target_stage:
            for ticket in self:
                ticket._apply_stage_side_effects(*previous[ticket.id])

        if 'assigned_user_id' in vals or 'requester_user_id' in vals:
            for ticket in self:
                ticket._subscribe_parties()

        return result

    def _subscribe_parties(self):
        """El solicitante y el responsable siguen el ticket por defecto."""
        self.ensure_one()

        partners = (
            self.requester_user_id.partner_id | self.assigned_user_id.partner_id
        )

        if partners:
            self.message_subscribe(partner_ids=partners.ids)

    # ==================================================================
    # Workflow
    # ==================================================================
    def _validate_transition(self, target, vals):
        """Valida el salto de etapa. Corre también al arrastrar en el kanban."""
        self.ensure_one()

        origin = self.stage_id

        if origin and origin != target and origin.next_stage_ids \
                and target not in origin.next_stage_ids:
            raise UserError(_(
                'No se puede pasar el ticket %(ref)s de «%(from)s» a «%(to)s». '
                'Transiciones permitidas: %(allowed)s.'
            ) % {
                'ref': self.name,
                'from': origin.name,
                'to': target.name,
                'allowed': ', '.join(origin.next_stage_ids.mapped('name')),
            })

        if target.requires_assignee and not (
                vals.get('assigned_user_id') or self.assigned_user_id):
            raise UserError(_(
                'Asigná un responsable antes de pasar el ticket %(ref)s a '
                '«%(stage)s».'
            ) % {'ref': self.name, 'stage': target.name})

        if target.requires_resolution and not (
                vals.get('resolution_type') or self.resolution_type):
            raise UserError(_(
                'Indicá el tipo de resolución antes de pasar el ticket '
                '%(ref)s a «%(stage)s».'
            ) % {'ref': self.name, 'stage': target.name})

    def _apply_stage_side_effects(self, previous_stage, previous_open):
        """Sella fechas y lleva la cuenta del tiempo en pausa."""
        self.ensure_one()

        now = fields.Datetime.now()
        values = {}

        if self.stage_id.stage_type == 'in_progress' and not previous_open:
            values['date_open'] = now

        if self.stage_id.stage_type in CLOSED_STAGE_TYPES:
            if not self.date_closed:
                values['date_closed'] = now
        elif self.date_closed:
            values['date_closed'] = False

        was_paused = previous_stage.stops_sla
        is_paused = self.stage_id.stops_sla

        if is_paused and not was_paused:
            values['sla_pause_start'] = now
        elif was_paused and not is_paused and self.sla_pause_start:
            paused = (now - self.sla_pause_start).total_seconds() / 3600.0
            values['sla_paused_hours'] = (self.sla_paused_hours or 0.0) + paused
            values['sla_pause_start'] = False

        if values:
            self.write(values)

    def _move_to_stage_type(self, stage_type):
        stage = self.env['it.stage'].search(
            [('stage_type', '=', stage_type)], order='sequence, id', limit=1
        )

        if not stage:
            raise UserError(_(
                'No hay ninguna etapa configurada de tipo «%s».'
            ) % stage_type)

        self.write({'stage_id': stage.id})

    # ==================================================================
    # Acciones
    # ==================================================================
    def action_take(self):
        self.write({'assigned_user_id': self.env.user.id})

    def action_start(self):
        self._move_to_stage_type('in_progress')

    def action_wait_user(self):
        self._move_to_stage_type('waiting')

    def action_toggle_blocked(self):
        for ticket in self:
            ticket.kanban_state = (
                'normal' if ticket.kanban_state == 'blocked' else 'blocked'
            )

    def action_resolve(self):
        for ticket in self:
            if not ticket.resolution_type:
                raise UserError(_(
                    'Completá el tipo de resolución del ticket %s antes de '
                    'cerrarlo.'
                ) % ticket.name)

        self._move_to_stage_type('done')

    def action_cancel(self):
        self._move_to_stage_type('cancelled')

    def action_reopen(self):
        for ticket in self:
            if not ticket.is_closed:
                raise UserError(_(
                    'El ticket %s no está cerrado.'
                ) % ticket.name)

        self._move_to_stage_type('in_progress')

    def action_generate_assignments(self):
        """Genera las reservas que faltan para cubrir las líneas del ticket."""
        created = self.env['it.assignment']

        for ticket in self:
            if not ticket.requester_employee_id:
                raise UserError(_(
                    'Indicá el empleado solicitante del ticket %s.'
                ) % ticket.name)

            if not ticket.line_ids:
                raise UserError(_(
                    'Cargá al menos un producto o servicio en las líneas del '
                    'ticket %s.'
                ) % ticket.name)

            created |= ticket.line_ids._generate_assignments()

        if not created:
            raise UserError(_(
                'No había nada pendiente de reservar: todas las líneas ya '
                'están cubiertas.'
            ))

        return self.action_open_assignments()

    def action_set_asset_maintenance(self):
        for ticket in self:
            if not ticket.asset_id:
                raise UserError(_(
                    'El ticket %s no tiene un equipo relacionado.'
                ) % ticket.name)

            ticket.asset_id.action_set_maintenance()

    def action_open_assignments(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Asignaciones de %s') % self.name,
            'res_model': 'it.assignment',
            'view_mode': 'tree,form',
            'domain': [('ticket_id', '=', self.id)],
            'context': {
                'default_ticket_id': self.id,
                'default_employee_id': self.requester_employee_id.id,
                'default_user_id': self.requester_user_id.id,
            },
        }

    def action_open_children(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Subtareas de %s') % self.name,
            'res_model': 'it.ticket',
            'view_mode': 'tree,kanban,form',
            'domain': [('parent_id', '=', self.id)],
            'context': {
                'default_parent_id': self.id,
                'default_team_id': self.team_id.id,
                'default_requester_employee_id': self.requester_employee_id.id,
                'default_requester_user_id': self.requester_user_id.id,
            },
        }

    # ==================================================================
    # Cron
    # ==================================================================
    @api.model
    def _cron_refresh_sla(self):
        """Refresca el reloj de los tickets abiertos.

        sla_status es un compute almacenado cuya dependencia real es el paso
        del tiempo, que no dispara recálculo por sí solo. Sin este cron el
        tablero muestra en verde tickets que vencieron anoche.
        """
        tickets = self.search([
            ('is_closed', '=', False),
            ('date_deadline', '!=', False),
        ])

        if not tickets:
            return

        tickets._compute_sla_status()
        tickets.flush(['sla_status', 'sla_progress'])
