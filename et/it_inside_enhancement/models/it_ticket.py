# -*- coding: utf-8 -*-

from datetime import datetime, time, timedelta

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .sequence_utils import next_reference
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

    # El adjunto del portal va en un campo propio además de quedar como
    # adjunto del chatter: en el chatter se pierde entre los mensajes, y lo
    # primero que mira el técnico al abrir una incidencia es la captura.
    portal_attachment = fields.Binary(
        string='Captura o archivo',
        attachment=True,
        copy=False,
        help='Lo que adjuntó quien creó el ticket desde el portal interno.'
    )

    portal_attachment_name = fields.Char(
        string='Nombre del archivo adjunto',
        copy=False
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
        string='Grupo de soporte',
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

    date_first_response = fields.Datetime(
        string='Primera respuesta',
        readonly=True,
        copy=False,
        help='Primera vez que IT dio señales de vida: se tomó el ticket o se '
             'le respondió al solicitante, lo que pase antes.'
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

    date_assign_deadline = fields.Datetime(
        string='Vence primera respuesta',
        compute='_compute_date_deadline',
        store=True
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

    assign_sla_status = fields.Selection([
        ('on_track', 'En plazo'),
        ('at_risk', 'En riesgo'),
        ('breached', 'Vencido'),
        ('met', 'Cumplido'),
        ('paused', 'En pausa'),
    ], string='SLA de primera respuesta', compute='_compute_sla_status',
        store=True)

    time_to_first_response = fields.Float(
        string='Horas hasta la primera respuesta',
        compute='_compute_durations',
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

    template_id = fields.Many2one(
        'it.ticket.template',
        string='Generado desde la plantilla',
        readonly=True,
        copy=False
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

    # Para que el técnico vea en qué condición está el equipo sin salir del
    # ticket, y para poder esconder los botones que ya no aplican.
    asset_state = fields.Selection(
        related='asset_id.state',
        string='Condición del equipo',
        readonly=True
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
    def _read_group_stage_ids(self, stages, domain):
        """Muestra todas las etapas en el kanban, aunque estén vacías.

        v19: group_expand recibe (registros, dominio); el orden ya no llega y
        se usa el _order de it.stage.
        """
        return stages.search([])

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

    @api.depends('sla_id', 'sla_id.time_to_close', 'sla_id.time_to_assign',
                 'create_date', 'sla_paused_hours')
    def _compute_date_deadline(self):
        for ticket in self:
            if not ticket.sla_id or not ticket.create_date:
                ticket.date_deadline = False
                ticket.date_assign_deadline = False
                continue

            paused = ticket.sla_paused_hours or 0.0

            hours = ticket.sla_id.time_to_close + paused
            ticket.date_deadline = ticket._plan_hours(hours, ticket.create_date)

            if ticket.sla_id.time_to_assign:
                ticket.date_assign_deadline = ticket._plan_hours(
                    ticket.sla_id.time_to_assign + paused, ticket.create_date
                )
            else:
                ticket.date_assign_deadline = False

    @api.depends('date_deadline', 'date_assign_deadline', 'date_closed',
                 'date_first_response', 'is_closed', 'create_date',
                 'stage_id.stops_sla')
    def _compute_sla_status(self):
        now = fields.Datetime.now()

        for ticket in self:
            ticket.assign_sla_status = ticket._assign_sla_status(now)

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

    def _assign_sla_status(self, now):
        """Estado del plazo de primera respuesta.

        Se cierra en cuanto hay respuesta: a diferencia del plazo de
        resolución, este no vuelve a moverse una vez que alguien contestó.
        """
        self.ensure_one()

        deadline = self.date_assign_deadline

        if not deadline:
            return False

        if self.date_first_response:
            return 'met' if self.date_first_response <= deadline else 'breached'

        if self.is_closed:
            # Cerrado sin que nadie contestara: cuenta como incumplido.
            return 'breached'

        if self.stage_id.stops_sla:
            return 'paused'

        if now > deadline:
            return 'breached'

        total = (deadline - self.create_date).total_seconds()
        if total > 0 and (deadline - now).total_seconds() / total < AT_RISK_THRESHOLD:
            return 'at_risk'

        return 'on_track'

    @api.depends('date_closed', 'date_first_response', 'create_date')
    def _compute_durations(self):
        for ticket in self:
            if ticket.date_closed and ticket.create_date:
                delta = ticket.date_closed - ticket.create_date
                ticket.time_to_close = delta.total_seconds() / 3600.0
            else:
                ticket.time_to_close = 0.0

            if ticket.date_first_response and ticket.create_date:
                delta = ticket.date_first_response - ticket.create_date
                ticket.time_to_first_response = delta.total_seconds() / 3600.0
            else:
                ticket.time_to_first_response = 0.0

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
                vals['name'] = next_reference(
                    self.env,
                    'it_inside_enhancement.seq_it_inside_enhancement_it_ticket',
                    'it.ticket',
                ) or _('Nuevo')

        tickets = super().create(vals_list)

        for ticket in tickets:
            ticket._subscribe_parties()
            ticket._notify_team_of_new_ticket()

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

        if vals.get('assigned_user_id'):
            # Tomar el ticket cuenta como primera respuesta: es la señal de
            # que IT lo vio, aunque todavía no haya escrito nada.
            self.filtered(lambda t: not t.date_first_response).write({
                'date_first_response': fields.Datetime.now(),
            })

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
    # Correo y chatter
    # ==================================================================
    def _track_subtype(self, init_values):
        self.ensure_one()

        if 'stage_id' in init_values and self.stage_id:
            if self.stage_id.stage_type == 'done':
                return self.env.ref(
                    'it_inside_enhancement.mt_ticket_resolved',
                    raise_if_not_found=False
                ) or super()._track_subtype(init_values)

            return self.env.ref(
                'it_inside_enhancement.mt_ticket_stage',
                raise_if_not_found=False
            ) or super()._track_subtype(init_values)

        return super()._track_subtype(init_values)

    def message_post(self, **kwargs):
        message = super().message_post(**kwargs)

        if message:
            self._handle_reply(message)

        return message

    def _is_requester_partner(self, partner):
        self.ensure_one()

        return partner and partner in (
            self.requester_user_id.partner_id
            | self.requester_employee_id.user_id.partner_id
        )

    def _handle_reply(self, message):
        """Reacciona a una respuesta en el chatter.

        Del solicitante: saca el ticket de la espera, que es donde los tickets
        se mueren si nadie mira. De un técnico: cuenta como primera respuesta.
        """
        self.ensure_one()

        comment = self.env.ref('mail.mt_comment', raise_if_not_found=False)

        if not comment or message.subtype_id != comment:
            return

        if message.message_type not in ('comment', 'email'):
            return

        if self._is_requester_partner(message.author_id):
            self._reopen_after_requester_reply()
        elif not self.date_first_response:
            self.sudo().write({'date_first_response': fields.Datetime.now()})

    def _reopen_after_requester_reply(self):
        self.ensure_one()

        if self.is_closed or not self.stage_id.stops_sla:
            return

        target = self.env['it.stage'].search(
            [('stage_type', '=', 'in_progress')], order='sequence, id', limit=1
        )

        if not target:
            return

        self.with_context(it_skip_stage_validation=True).write({
            'stage_id': target.id,
        })

        self.message_post(
            body=_('El solicitante respondió: el ticket vuelve a «%s» y el '
                   'reloj de SLA se reanuda.') % target.name,
            message_type='notification',
        )

    def _notify_team_of_new_ticket(self):
        """Avisa por correo a los integrantes del grupo que entró un ticket.

        Va por message_notify y no por message_subscribe a propósito: es un
        aviso puntual para que alguien lo tome, no una suscripción a todo lo
        que pase después. Con cinco técnicos suscriptos a cada ticket, en dos
        semanas nadie lee más los correos de la mesa de ayuda.

        Quien lo toma queda como seguidor por _subscribe_parties, y a partir
        de ahí sí recibe el seguimiento completo.
        """
        self.ensure_one()

        # El portal define el grupo recién después de crear el ticket, para
        # que la elección del empleado le gane al ruteo por categoría. Ahí
        # difiere el aviso y lo dispara cuando el grupo ya es el definitivo.
        if self.env.context.get('it_defer_team_notification'):
            return

        team = self.team_id

        if not team or not team.notify_members_on_new:
            return

        # Ya tiene dueño: no hay nada que ofrecer.
        if self.assigned_user_id:
            return

        partners = team.notification_partners(
            exclude_users=self.requester_user_id
        )

        if not partners:
            return

        self.message_notify(
            partner_ids=partners.ids,
            subject=_('Ticket sin tomar: %s') % self.subject,
            body=self._new_ticket_notification_body(),
        )

    def _new_ticket_notification_body(self):
        """Lo mínimo para decidir si tomarlo sin tener que abrirlo."""
        self.ensure_one()

        def label(field_name):
            selection = dict(self._fields[field_name].selection)
            return selection.get(self[field_name], '')

        filas = [
            (_('Solicitante'), self.requester_employee_id.name
                or self.requester_user_id.name or _('Sin identificar')),
            (_('Tipo'), label('type')),
            (_('Prioridad'), label('priority')),
        ]

        if self.category_id:
            filas.append((_('Categoría'), self.category_id.display_name))

        if self.location:
            filas.append((_('Ubicación'), self.location))

        if self.date_deadline:
            filas.append((
                _('Vence'),
                fields.Datetime.to_string(self.date_deadline),
            ))

        # v19: message_notify escapa el cuerpo cuando es str. Se arma con
        # Markup: el HTML propio pasa como HTML y los datos del ticket, que
        # escribe el solicitante, quedan escapados.
        detalle = Markup('').join(
            Markup('<li><b>%s:</b> %s</li>') % (etiqueta, valor)
            for etiqueta, valor in filas if valor
        )

        cuerpo = Markup('<p>%s</p><ul>%s</ul>') % (
            _('Entró un ticket sin responsable en tu grupo de soporte.'),
            detalle,
        )

        if self.description:
            cuerpo += Markup('<p>%s</p>') % Markup('<br/>').join(
                self.description[:400].split('\n')
            )

        cuerpo += Markup('<p>%s</p>') % Markup(_(
            'Abrilo con el botón de abajo y usá <b>Tomar</b> si te lo quedás.'
        ))

        return cuerpo

    # ==================================================================
    # Workflow
    # ==================================================================
    def _validate_transition(self, target, vals):
        """Valida el salto de etapa. Corre también al arrastrar en el kanban."""
        self.ensure_one()

        # Única excepción: la reapertura automática cuando el solicitante
        # responde. Es una transición del sistema, no de una persona, y si la
        # bloqueáramos el ticket quedaría en pausa para siempre.
        if self.env.context.get('it_skip_stage_validation'):
            return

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

        # El seguimiento de etapa ya avisa, pero el solicitante quiere leer
        # qué se hizo, no que cambió una etapa.
        for ticket in self:
            ticket.message_post(
                body=Markup(_('<p><b>Ticket resuelto.</b></p><p>%s</p>')) % (
                    ticket.resolution or dict(
                        ticket._fields['resolution_type'].selection
                    ).get(ticket.resolution_type, '')
                ),
                subtype_xmlid='it_inside_enhancement.mt_ticket_resolved',
            )

    def action_cancel(self):
        self._move_to_stage_type('cancelled')

    def action_reopen(self):
        for ticket in self:
            if not ticket.is_closed:
                raise UserError(_(
                    'El ticket %s no está cerrado.'
                ) % ticket.name)

        self._move_to_stage_type('in_progress')

    # ------------------------------------------------------------------
    # El equipo reportado en el ticket
    # ------------------------------------------------------------------
    def _apply_asset_condition(self, condition):
        """Saca de circulación el equipo del ticket sin salir del ticket.

        Si alguien lo tiene entregado se registra la devolución con esa
        condición en lugar de tocar el estado a mano: cerrar la asignación
        es parte de sacarlo de circulación. Cambiando solo el estado del
        equipo, quedaría en mantenimiento o dado de baja pero figurando en
        poder de una persona que ya no lo tiene.
        """
        self.ensure_one()

        asset = self.asset_id

        if not asset:
            raise UserError(_(
                'Este ticket no tiene un equipo asociado. Cargalo en «Equipo '
                'relacionado» y volvé a intentar.'
            ))

        assignment = asset.current_assignment_id

        if assignment and assignment.state == 'active':
            assignment._apply_return(
                condition=condition,
                notes=_('Devuelto desde el ticket %s.') % self.name,
            )
        else:
            asset.write({'state': condition})

        etiqueta = dict(
            asset._fields['state'].selection
        ).get(condition, condition)

        self.message_post(
            body=Markup(_(
                'El equipo <b>%(asset)s</b> pasó a «%(state)s» desde este '
                'ticket.'
            )) % {'asset': asset.display_name, 'state': etiqueta},
            message_type='notification',
        )

        return True

    def action_asset_to_maintenance(self):
        return self._apply_asset_condition('maintenance')

    def action_asset_retire(self):
        return self._apply_asset_condition('retired')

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
            'view_mode': 'list,form',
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
            'view_mode': 'list,kanban,form',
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
            '|',
            ('date_deadline', '!=', False),
            ('date_assign_deadline', '!=', False),
        ])

        if not tickets:
            return

        tickets._compute_sla_status()
        tickets.flush_recordset(
            ['sla_status', 'sla_progress', 'assign_sla_status']
        )

    def action_renumber_placeholders(self):
        """Repone el número de los tickets que quedaron llamados «Nuevo».

        Existen porque la secuencia devolvía False sin avisar. Se numeran en
        orden de creación para que la cronología quede coherente con el resto.
        """
        pendientes = self.filtered(
            lambda t: not t.name or t.name in ('Nuevo', 'New')
        ).sorted('id')

        renumerados = 0

        for ticket in pendientes:
            reference = next_reference(
                self.env,
                'it_inside_enhancement.seq_it_inside_enhancement_it_ticket',
                'it.ticket',
            )

            if reference:
                ticket.name = reference
                renumerados += 1

        if renumerados:
            message = _('Se renumeraron %s tickets.') % renumerados
        elif pendientes:
            message = _(
                'Hay %s tickets sin número pero no se pudo leer la secuencia. '
                'Revisá Ajustes → Técnico → Secuencias.'
            ) % len(pendientes)
        else:
            message = _('No había tickets sin número en la selección.')

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Numeración de tickets'),
                'message': message,
                'type': 'success' if renumerados else 'warning',
                'sticky': False,
            },
        }

    # ==================================================================
    # Panel
    # ==================================================================
    def _avg_open_hours(self):
        """Horas promedio que llevan abiertos los tickets del recordset."""
        if not self:
            return 0.0

        now = fields.Datetime.now()
        dated = self.filtered('create_date')

        if not dated:
            return 0.0

        total = sum(
            (now - ticket.create_date).total_seconds() for ticket in dated
        )

        return round(total / len(dated) / 3600.0, 1)

    @staticmethod
    def _sla_success_rate(tickets):
        """Porcentaje cerrado dentro del plazo. False si no hay con qué medir."""
        measurable = tickets.filtered('sla_status')

        if not measurable:
            return False

        met = len(measurable.filtered(lambda t: t.sla_status == 'met'))

        return round(met * 100.0 / len(measurable), 1)

    @api.model
    def get_dashboard_data(self):
        """Cifras del panel «Mi trabajo», consumidas por el controlador JS.

        Va en Python y no en JS a propósito: acá se puede testear, y el JS
        queda reducido a pintar.
        """
        uid = self.env.uid
        now = fields.Datetime.now()
        today_start = datetime.combine(
            fields.Date.context_today(self), time.min
        )
        week_ago = now - timedelta(days=7)

        # --- Mis tickets, por prioridad ---------------------------------
        mine = self.search([
            ('assigned_user_id', '=', uid),
            ('is_closed', '=', False),
        ])

        buckets = {
            'all': mine,
            'high': mine.filtered(lambda t: t.priority == '2'),
            'urgent': mine.filtered(lambda t: t.priority == '3'),
        }

        my_tickets = {
            key: {
                'open': len(records),
                'avg_hours': records._avg_open_hours(),
                'breached': len(
                    records.filtered(lambda t: t.sla_status == 'breached')
                ),
            }
            for key, records in buckets.items()
        }

        # --- Mi desempeño ------------------------------------------------
        closed_today = self.search([
            ('assigned_user_id', '=', uid),
            ('is_closed', '=', True),
            ('date_closed', '>=', fields.Datetime.to_string(today_start)),
        ])

        closed_week = self.search([
            ('assigned_user_id', '=', uid),
            ('is_closed', '=', True),
            ('date_closed', '>=', fields.Datetime.to_string(week_ago)),
        ])

        team = self._user_teams()[:1]

        performance = {
            'today': {
                'closed': len(closed_today),
                'sla_rate': self._sla_success_rate(closed_today),
            },
            'week': {
                'closed': round(len(closed_week) / 7.0, 1),
                'sla_rate': self._sla_success_rate(closed_week),
            },
            'target': {
                'closed': team.daily_target if team else 1,
                'sla_rate': team.sla_target_rate if team else 85.0,
            },
        }

        return {
            'my_tickets': my_tickets,
            'performance': performance,
            'teams': self._team_dashboard_cards(),
        }

    @api.model
    def _user_teams(self):
        """Los equipos del usuario; si no está en ninguno, todos."""
        Team = self.env['it.team']

        teams = Team.search([
            '|',
            ('member_ids', 'in', self.env.uid),
            ('leader_id', '=', self.env.uid),
        ])

        return teams or Team.search([])

    @api.model
    def _team_dashboard_cards(self):
        week_ago = fields.Datetime.to_string(
            fields.Datetime.now() - timedelta(days=7)
        )
        cards = []

        for team in self._user_teams():
            base = [('team_id', '=', team.id)]
            open_domain = base + [('is_closed', '=', False)]

            cards.append({
                'id': team.id,
                'name': team.name,
                'closed_week': self.search_count(
                    base + [('is_closed', '=', True),
                            ('date_closed', '>=', week_ago)]),
                'open': self.search_count(open_domain),
                'unassigned': self.search_count(
                    open_domain + [('assigned_user_id', '=', False)]),
                'urgent': self.search_count(
                    open_domain + [('priority', '=', '3')]),
                'breached': self.search_count(
                    open_domain + [('sla_status', '=', 'breached')]),
            })

        return cards
