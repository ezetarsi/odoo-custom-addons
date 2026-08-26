# -*- coding: utf-8 -*-

import logging

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.osv import expression

from .constants import (
    ASSIGNMENT_HOLDERS,
    DELIVERY_NOTICE_TEAM_CODE,
    NOTIFY_HOLDER,
)
from .sequence_utils import resolve_sequence

_logger = logging.getLogger(__name__)

LIVE_STATES = ('reserved', 'active')
CLOSED_STATES = ('returned', 'cancelled')

# Condición en la que vuelve el equipo -> ciclo de vida que le queda.
RETURN_CONDITIONS = [
    ('ok', 'En buen estado'),
    ('maintenance', 'Con falla — a mantenimiento'),
    ('lost', 'No se recuperó — perdido'),
    ('retired', 'Fin de vida útil — retirado'),
]

RETURN_CONDITION_TO_ASSET_STATE = {
    'ok': 'available',
    'maintenance': 'maintenance',
    'lost': 'lost',
    'retired': 'retired',
}

UNIQUE_INDEX_NAME = 'it_assignment_one_live_per_asset'

# Tiene que coincidir con data/ir_sequence_data.xml. Se repite acá para poder
# reparar el registro si quedó con el escape sin resolver.
ASSIGNMENT_PREFIX = 'ASG/%(range_year)s/%(range_month)s/'


class ItAssignment(models.Model):
    _name = 'it.assignment'
    _description = 'Asignación de producto / servicio IT'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    # Por fecha de entrega y no de creación: al cargar entregas viejas, lo
    # importante es cuándo pasaron, no cuándo se registraron. Las que todavía
    # no se entregaron quedan arriba, que es donde hay algo para hacer.
    _order = 'date_assign desc, id desc'

    name = fields.Char(
        string='Referencia',
        required=True,
        copy=False,
        default=lambda self: _('Nuevo'),
        tracking=True
    )

    catalog_id = fields.Many2one(
        'it.catalog',
        string='Producto / Servicio',
        required=True,
        tracking=True,
        index=True
    )

    catalog_type = fields.Selection(
        related='catalog_id.type',
        string='Tipo',
        store=True
    )

    # Para avisar del cargador. Esta pantalla entrega una sola cosa, así que
    # no puede agregarlo sola sin inventar asignaciones que nadie pidió: lo
    # que hace es recordarlo y mandar al asistente de entrega múltiple, que
    # sí las arma como corresponde.
    accessory_ids = fields.Many2many(
        related='catalog_id.accessory_ids',
        string='Se entrega junto con'
    )

    requires_asset = fields.Boolean(
        related='catalog_id.requires_asset',
        string='Se entrega un equipo con ficha propia'
    )

    tracking = fields.Selection(
        related='catalog_id.tracking',
        string='Cómo se rastrea'
    )

    is_consumable = fields.Boolean(
        related='catalog_id.is_consumable',
        string='Se consume al entregar',
        store=True
    )

    asset_id = fields.Many2one(
        'it.asset',
        string='Equipo',
        tracking=True,
        index=True
    )

    # --- A quién se le entrega ------------------------------------------
    assigned_to = fields.Selection(
        ASSIGNMENT_HOLDERS,
        string='Se entrega a',
        required=True,
        default='employee',
        tracking=True,
        help='Una impresora de Logística es del área, no de una persona: si '
             'se la asignáramos a alguien, el día que esa persona se va queda '
             'figurando que se la llevó.'
    )

    employee_id = fields.Many2one(
        'hr.employee',
        string='Empleado',
        tracking=True,
        index=True
    )

    area_id = fields.Many2one(
        'it.area',
        string='Área de trabajo',
        tracking=True,
        index=True
    )

    holder_name = fields.Char(
        string='En poder de',
        compute='_compute_holder_name',
        store=True
    )

    user_id = fields.Many2one(
        'res.users',
        string='Usuario',
        tracking=True,
        index=True
    )

    ticket_id = fields.Many2one(
        'it.ticket',
        string='Ticket origen',
        tracking=True,
        index=True
    )

    ticket_line_id = fields.Many2one(
        'it.ticket.line',
        string='Línea de origen',
        index=True,
        ondelete='set null'
    )

    state = fields.Selection([
        ('draft', 'Borrador'),
        ('reserved', 'Reservada'),
        ('active', 'Entregada'),
        ('returned', 'Devuelta'),
        ('cancelled', 'Cancelada'),
    ], string='Estado', default='draft', required=True, tracking=True,
        help='Reservada ya bloquea la unidad sin afirmar que se entregó.')

    # Editables a propósito: al cargar equipamiento que la gente ya tiene hace
    # años, la fecha real importa más que la de hoy. Si se dejan vacías, las
    # completa la acción correspondiente con el momento actual.
    date_reserved = fields.Datetime(
        string='Fecha de reserva',
        copy=False
    )

    date_assign = fields.Datetime(
        string='Fecha de entrega',
        copy=False,
        tracking=True,
        help='Cuándo se entregó realmente. Cargala antes de pulsar Entregar '
             'si estás registrando algo que ya pasó.'
    )

    date_return = fields.Datetime(
        string='Fecha de devolución',
        copy=False,
        tracking=True
    )

    return_condition = fields.Selection(
        RETURN_CONDITIONS,
        string='Condición de devolución',
        readonly=True,
        copy=False
    )

    notes = fields.Text(
        string='Observaciones'
    )

    active = fields.Boolean(
        string='Activo',
        default=True
    )

    # ------------------------------------------------------------------
    # Invariante en base de datos
    # ------------------------------------------------------------------
    def init(self):
        self._clean_holder_followers()
        self._create_live_assignment_index()

    def _clean_holder_followers(self):
        """Saca al empleado de los seguidores de su propia asignación.

        Ver NOTIFY_HOLDER en constants.py: desactivar la suscripción
        automática solo sirve de acá en adelante, y a quien ya quedó siguiendo
        una asignación le seguirían llegando los correos de siempre. Se borra
        solo el seguidor que puso Odoo por `user_id`, no los que alguien haya
        agregado a mano.
        """
        if NOTIFY_HOLDER:
            return

        self._cr.execute(
            """
            DELETE FROM mail_followers f
             USING it_assignment a, res_users u
             WHERE f.res_model = 'it.assignment'
               AND f.res_id = a.id
               AND a.user_id = u.id
               AND f.partner_id = u.partner_id
            """
        )

        if self._cr.rowcount:
            _logger.info(
                'it.assignment: %s empleados dejaron de seguir su propia '
                'asignación y ya no reciben los avisos de Odoo.',
                self._cr.rowcount,
            )

    def _message_auto_subscribe_followers(self, updated_values,
                                          default_subtype_ids):
        """Odoo suscribe al «responsable» y acá el responsable no existe.

        Esta es la que manda el «Ha sido asignado a…»: la implementación de
        mail.thread devuelve el usuario de `user_id` junto con la plantilla
        mail.message_user_assigned, y de ahí sale el correo apenas se guarda
        la asignación. Devolviendo la lista vacía no se suscribe a nadie y no
        se manda nada. Ver NOTIFY_HOLDER en constants.py.
        """
        if NOTIFY_HOLDER:
            return super()._message_auto_subscribe_followers(
                updated_values, default_subtype_ids
            )

        return []

    def _create_live_assignment_index(self):
        """Una sola asignación viva por unidad física, garantizado por Postgres.

        No alcanza con validarlo en Python: dos técnicos reservando la misma
        notebook en el mismo instante pasan los dos por el constrains. Como
        _sql_constraints no admite cláusula WHERE, el índice parcial va acá.
        """
        self._cr.execute(
            "SELECT 1 FROM pg_indexes WHERE indexname = %s", (UNIQUE_INDEX_NAME,)
        )
        if self._cr.fetchone():
            return

        self._cr.execute(
            """
            SELECT asset_id, count(*)
              FROM it_assignment
             WHERE asset_id IS NOT NULL
               AND state IN ('reserved', 'active')
          GROUP BY asset_id
            HAVING count(*) > 1
            """
        )
        duplicates = self._cr.fetchall()

        if duplicates:
            _logger.error(
                'it.assignment: no se pudo crear el índice único %s porque hay '
                'unidades con más de una asignación viva: %s. Resolvé esas '
                'asignaciones y volvé a actualizar el módulo.',
                UNIQUE_INDEX_NAME,
                ', '.join(str(asset_id) for asset_id, _count in duplicates),
            )
            return

        self._cr.execute(
            """
            CREATE UNIQUE INDEX {name}
                ON it_assignment (asset_id)
             WHERE state IN ('reserved', 'active') AND asset_id IS NOT NULL
            """.format(name=UNIQUE_INDEX_NAME)
        )

    # ------------------------------------------------------------------
    # Validaciones
    # ------------------------------------------------------------------
    @api.constrains('catalog_id', 'asset_id', 'state')
    def _check_asset_coherence(self):
        for assignment in self:
            asset = assignment.asset_id

            if asset and asset.catalog_id != assignment.catalog_id:
                raise ValidationError(_(
                    'El equipo %s es de otro producto del catálogo.'
                ) % asset.display_name)

            if assignment.state not in LIVE_STATES:
                continue

            if assignment.catalog_id.requires_asset and not asset:
                raise ValidationError(_(
                    '«%s» se entrega como equipo físico: elegí cuál.'
                ) % assignment.catalog_id.display_name)

            if asset and asset.state in ('draft', 'lost', 'retired'):
                raise ValidationError(_(
                    'El equipo %(asset)s está «%(state)s» y no se puede '
                    'entregar.'
                ) % {
                    'asset': asset.display_name,
                    'state': dict(
                        asset._fields['state'].selection
                    ).get(asset.state, asset.state),
                })

            if asset and asset.parent_asset_id:
                raise ValidationError(_(
                    'El equipo %(asset)s es un componente montado en '
                    '%(parent)s: se entrega junto con él, no por separado.'
                ) % {
                    'asset': asset.display_name,
                    'parent': asset.parent_asset_id.display_name,
                })

    @api.depends('assigned_to', 'employee_id', 'area_id')
    def _compute_holder_name(self):
        for assignment in self:
            if assignment.assigned_to == 'area':
                assignment.holder_name = assignment.area_id.display_name or ''
            else:
                assignment.holder_name = assignment.employee_id.name or ''

    @api.constrains('assigned_to', 'employee_id', 'area_id')
    def _check_holder(self):
        """Exactamente un destinatario: o una persona o un área."""
        for assignment in self:
            if assignment.assigned_to == 'employee':
                if not assignment.employee_id:
                    raise ValidationError(
                        _('Elegí a qué empleado se le entrega.')
                    )
            elif not assignment.area_id:
                raise ValidationError(
                    _('Elegí a qué área de trabajo se le entrega.')
                )

    @api.onchange('assigned_to')
    def _onchange_assigned_to(self):
        """Limpia el destinatario que dejó de aplicar, para que no queden
        los dos cargados y el registro diga dos cosas a la vez."""
        if self.assigned_to == 'area':
            self.employee_id = False
            self.user_id = False
        else:
            self.area_id = False

    @api.constrains('catalog_id', 'state')
    def _check_not_internal(self):
        """Lo de uso interno vive en una sede, no se le da a nadie."""
        for assignment in self:
            if assignment.state not in LIVE_STATES:
                continue

            if assignment.catalog_id.usage == 'internal':
                raise ValidationError(_(
                    '«%s» es de uso interno de IT: no se entrega a personas. '
                    'Si esto cambió, sacale la marca de uso interno en el '
                    'catálogo.'
                ) % assignment.catalog_id.display_name)

    @api.constrains('date_reserved', 'date_assign', 'date_return')
    def _check_date_order(self):
        """Con las fechas editables conviene atajar el error de tipeo."""
        for assignment in self:
            if (assignment.date_reserved and assignment.date_assign
                    and assignment.date_assign < assignment.date_reserved):
                raise ValidationError(_(
                    'La entrega no puede ser anterior a la reserva en %s.'
                ) % assignment.name)

            if (assignment.date_assign and assignment.date_return
                    and assignment.date_return < assignment.date_assign):
                raise ValidationError(_(
                    'La devolución no puede ser anterior a la entrega en %s.'
                ) % assignment.name)

    @api.constrains('catalog_id', 'state')
    def _check_seats(self):
        for assignment in self:
            catalog = assignment.catalog_id

            if (assignment.state not in LIVE_STATES
                    or catalog.requires_asset or not catalog.seats):
                continue

            used = self.search_count([
                ('catalog_id', '=', catalog.id),
                ('state', 'in', LIVE_STATES),
            ])

            if used > catalog.seats:
                raise ValidationError(_(
                    '«%(catalog)s» tiene %(seats)s puestos y ya hay %(used)s '
                    'entregados. Ampliá los puestos o registrá una devolución.'
                ) % {
                    'catalog': catalog.display_name,
                    'seats': catalog.seats,
                    'used': used,
                })

    # ------------------------------------------------------------------
    # ORM
    # ------------------------------------------------------------------
    @api.model
    def _next_reference(self):
        """Numeración mensual: ASG/2026/08/00001, reiniciando cada mes.

        Odoo, librado a su suerte, crea un rango anual y el contador reinicia
        una vez por año. Creando nosotros el rango del mes en curso, el
        reinicio pasa a ser mensual sin tocar nada del core.
        """
        sequence = resolve_sequence(
            self.env,
            'it_inside_enhancement.seq_it_inside_enhancement_it_assignment',
            'it.assignment',
        )

        if not sequence:
            return False

        # Red de seguridad: si el prefijo quedó con el escape sin resolver
        # («%%(range_year)s»), la referencia saldría con el marcador a la
        # vista. Se repara antes de pedir el número.
        if '%%(' in (sequence.prefix or ''):
            sequence.write({
                'prefix': ASSIGNMENT_PREFIX,
                'use_date_range': True,
            })

        if sequence.use_date_range:
            today = fields.Date.context_today(self)
            DateRange = self.env['ir.sequence.date_range'].sudo()

            existing = DateRange.search([
                ('sequence_id', '=', sequence.id),
                ('date_from', '<=', today),
                ('date_to', '>=', today),
            ], limit=1)

            if not existing:
                first = today.replace(day=1)
                DateRange.create({
                    'sequence_id': sequence.id,
                    'date_from': first,
                    'date_to': first + relativedelta(months=1, days=-1),
                })

        return sequence.next_by_id()

    def name_get(self):
        """Encabeza con el hostname, que es como el técnico busca la máquina.

        La referencia ASG/… se conserva como campo y sigue saliendo en el
        acta: es el número del documento y no puede depender de que el equipo
        tenga hostname, porque una licencia o un cable no tienen ninguno.
        """
        result = []

        for assignment in self:
            asset = assignment.asset_id
            partes = [asset.hostname or asset.name or assignment.name]

            if assignment.holder_name:
                partes.append(assignment.holder_name)

            result.append((assignment.id, ' · '.join(partes)))

        return result

    @api.model
    def _name_search(self, name, args=None, operator='ilike', limit=100,
                     name_get_uid=None):
        args = list(args or [])

        if name and operator in ('ilike', '=ilike', 'like', '=like', '='):
            domain = [
                '|', '|', '|',
                ('name', operator, name),
                ('asset_id.hostname', operator, name),
                ('asset_id.name', operator, name),
                ('holder_name', operator, name),
            ]
            args = expression.AND([domain, args])
            name = ''

        return super()._name_search(
            name, args, operator=operator, limit=limit,
            name_get_uid=name_get_uid
        )

    @api.onchange('employee_id')
    def _onchange_employee_id(self):
        """El usuario sale del empleado: elegirlos por separado invita a que
        queden dos personas distintas en el mismo registro."""
        if self.employee_id and self.employee_id.user_id:
            self.user_id = self.employee_id.user_id

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', _('Nuevo')) == _('Nuevo'):
                vals['name'] = self._next_reference() or _('Nuevo')

            state = vals.get('state', 'draft')
            if state == 'reserved' and not vals.get('date_reserved'):
                vals['date_reserved'] = fields.Datetime.now()
            if state == 'active' and not vals.get('date_assign'):
                vals['date_assign'] = fields.Datetime.now()

        return super().create(vals_list)

    def write(self, vals):
        protected = {
            'catalog_id', 'asset_id', 'employee_id', 'area_id', 'assigned_to',
        } & set(vals)

        if protected:
            for assignment in self:
                if assignment.state not in ('draft', 'reserved'):
                    raise UserError(_(
                        'No se puede cambiar el producto, la unidad ni el '
                        'destinatario de la asignación %(ref)s porque ya está '
                        '%(state)s. Cancelala y creá una nueva.'
                    ) % {
                        'ref': assignment.name,
                        'state': dict(
                            self._fields['state'].selection
                        ).get(assignment.state, assignment.state),
                    })

        return super().write(vals)

    def unlink(self):
        blocked = self.filtered(lambda a: a.state not in ('draft', 'cancelled'))

        if blocked:
            raise UserError(_(
                'Solo se pueden borrar asignaciones en borrador o canceladas. '
                'Devolvé o cancelá primero: %s'
            ) % ', '.join(blocked.mapped('name')))

        return super().unlink()

    # ------------------------------------------------------------------
    # Transiciones
    # ------------------------------------------------------------------
    def _ensure_asset_takeable(self):
        """Chequeo amable antes de bloquear una unidad.

        El índice único es la garantía real; esto existe para dar un mensaje
        entendible en vez de un error de base de datos.
        """
        for assignment in self:
            asset = assignment.asset_id
            if not asset:
                continue

            if asset.state != 'available':
                raise UserError(_(
                    'La unidad %(asset)s no está disponible (%(state)s).'
                ) % {
                    'asset': asset.name,
                    'state': dict(
                        asset._fields['state'].selection
                    ).get(asset.state, asset.state),
                })

            holder = asset.current_assignment_id
            if holder and holder != assignment:
                raise UserError(_(
                    'La unidad %(asset)s ya está tomada por la asignación '
                    '%(ref)s.'
                ) % {'asset': asset.name, 'ref': holder.name})

    def action_reserve(self):
        for assignment in self:
            if assignment.state != 'draft':
                raise UserError(_(
                    'Solo se pueden reservar asignaciones en borrador.'
                ))

        self._ensure_asset_takeable()

        # Reservar aparta del stock igual que reservar una unidad la bloquea:
        # si no, dos reservas seguidas prometerían el mismo cable.
        for assignment in self:
            if assignment.catalog_id.tracking == 'quantity':
                assignment.catalog_id.consume_stock()

        now = fields.Datetime.now()
        for assignment in self:
            assignment.write({
                'state': 'reserved',
                'date_reserved': assignment.date_reserved or now,
            })

    def action_deliver(self):
        for assignment in self:
            if assignment.state not in ('draft', 'reserved'):
                raise UserError(_(
                    'Solo se pueden entregar asignaciones en borrador o '
                    'reservadas.'
                ))

        self.filtered(lambda a: a.state == 'draft')._ensure_asset_takeable()

        # Solo lo que va directo de borrador a entregado descuenta acá: lo
        # reservado ya había apartado su stock al reservarse.
        for assignment in self:
            if (assignment.state == 'draft'
                    and assignment.catalog_id.tracking == 'quantity'):
                assignment.catalog_id.consume_stock()

        now = fields.Datetime.now()
        for assignment in self:
            # Se respeta lo que ya esté cargado: es la vía para registrar una
            # entrega vieja con su fecha real.
            entregada = assignment.date_assign or now
            assignment.write({
                'state': 'active',
                'date_assign': entregada,
                'date_reserved': assignment.date_reserved or entregada,
            })

        # Un solo correo por entrega, no uno por cosa entregada: el asistente
        # de entrega múltiple llama a este método con todo el lote junto.
        self._notify_delivery()

    # ------------------------------------------------------------------
    # Aviso de entrega
    # ------------------------------------------------------------------
    def _notify_delivery(self):
        """Manda el aviso de entrega al grupo de soporte que corresponde.

        Nunca frena la entrega: si no hay grupo configurado, si nadie tiene
        correo o si el render falla, se registra el problema y la entrega
        queda hecha igual. Avisar importa, pero registrar importa más.
        """
        if self.env.context.get('it_skip_delivery_notice'):
            return

        entregadas = self.filtered(lambda a: a.state == 'active')

        if not entregadas:
            return

        team = self._delivery_notice_team()

        if not team:
            _logger.warning(
                'No hay ningún grupo de soporte con código «%s»: no se envió '
                'el aviso de entrega. Creá el grupo o cambiá el código.',
                DELIVERY_NOTICE_TEAM_CODE,
            )
            return

        partners = team.notification_partners()

        if not partners:
            _logger.warning(
                'El grupo «%s» no tiene integrantes con correo cargado: no se '
                'envió el aviso de entrega.', team.display_name,
            )
            return

        for grupo in entregadas._group_by_holder():
            try:
                grupo._send_delivery_mail(partners)
            except Exception:
                _logger.exception(
                    'No se pudo enviar el aviso de entrega de %s.',
                    ', '.join(grupo.mapped('name')),
                )

    @api.model
    def _delivery_notice_team(self):
        return self.env['it.team'].sudo().search(
            [('code', '=ilike', DELIVERY_NOTICE_TEAM_CODE)], limit=1
        )

    def _group_by_holder(self):
        """Agrupa por destinatario: cada persona o área recibe su propio aviso.

        Normalmente es un solo grupo —una entrega es para alguien—, pero si
        alguien selecciona entregas de varias personas a la vez, mezclarlas en
        un correo daría un acta confusa.
        """
        grupos = {}

        for assignment in self:
            clave = (
                assignment.assigned_to,
                assignment.employee_id.id,
                assignment.area_id.id,
            )
            grupos.setdefault(clave, self.browse())
            grupos[clave] |= assignment

        return list(grupos.values())

    def _delivery_mail_values(self):
        """Lo que necesita la plantilla, ya separado en secciones.

        El equipamiento con ficha se lista con sus datos técnicos; lo demás
        —licencias, accesos, consumibles— va en una lista simple, porque de
        una cuenta de VPN no hay número de serie que mostrar.

        Lo físico a granel va aparte de los servicios: un cargador debajo del
        título «Servicios, licencias y accesos» se lee como un error, y es
        justo lo que más se entrega junto con una notebook.
        """
        equipos = self.filtered('asset_id')
        otros = self - equipos

        # `tracking = none` es literalmente «no es algo físico».
        accesorios = otros.filtered(
            lambda a: a.catalog_id.tracking != 'none'
        )
        servicios = otros - accesorios

        primera = self[0]

        # Las etiquetas de las sedes se resuelven acá y no en la plantilla:
        # llegar a _fields desde QWeb funciona a veces y falla otras según
        # cómo se compile la expresión.
        sedes = dict(
            self.env['it.asset']._fields['location'].selection
        )

        # Ídem las clases de aparato: sin esto el correo dice «Notebook Lenovo
        # T14» y no dice que es una notebook, que es lo primero que mira quien
        # lo recibe.
        dispositivos = dict(
            self.env['it.catalog']._fields['device_type'].selection
        )

        return {
            'sedes': sedes,
            'dispositivos': dispositivos,
            'assignments': self,
            'equipos': equipos,
            'accesorios': accesorios,
            'servicios': servicios,
            'holder_name': primera.holder_name,
            'is_area': primera.assigned_to == 'area',
            'employee': primera.employee_id,
            'area': primera.area_id,
            'date_assign': primera.date_assign,
            'ticket': primera.ticket_id,
            'notes': primera.notes,
        }

    def _delivery_subject(self):
        """«Asignación de equipo — Juan Pérez · Notebook Lenovo T14 (+2)».

        Con el destinatario solo, había que abrir el correo para saber si lo
        que se entregó fue una notebook o un cable. Lo que encabeza es lo que
        lleva ficha —el equipo— y no el primer renglón de la lista, que puede
        ser el cargador.
        """
        holder = self[0].holder_name or _('sin destinatario')
        principal = (self.filtered('asset_id') or self)[0].catalog_id
        detalle = principal.name or ''

        if len(self) > 1:
            detalle = _('%(item)s (+%(resto)s)') % {
                'item': detalle,
                'resto': len(self) - 1,
            }

        if not detalle:
            return _('Asignación de equipo — %s') % holder

        return _('Asignación de equipo — %(holder)s · %(detalle)s') % {
            'holder': holder,
            'detalle': detalle,
        }

    def _send_delivery_mail(self, partners):
        body = self.env['ir.qweb']._render(
            'it_inside_enhancement.assignment_delivery_email',
            self._delivery_mail_values(),
        )

        subject = self._delivery_subject()

        # Sin send() a propósito: el cron de correo lo despacha en menos de un
        # minuto y la pantalla no queda esperando al servidor SMTP.
        self.env['mail.mail'].sudo().create({
            'subject': subject,
            'body_html': body,
            'recipient_ids': [(6, 0, partners.ids)],
            'auto_delete': True,
        })

        destinatarios = ', '.join(partners.mapped('name'))

        for assignment in self:
            assignment.message_post(
                body=_('Aviso de entrega enviado a: %s.') % destinatarios,
                message_type='notification',
            )

    def action_open_return_wizard(self):
        self.ensure_one()

        if self.state != 'active':
            raise UserError(_('Solo se pueden devolver asignaciones entregadas.'))

        if self.is_consumable:
            raise UserError(_(
                '«%s» se consume al entregarse: no hay nada que devolver.'
            ) % self.catalog_id.display_name)

        return {
            'type': 'ir.actions.act_window',
            'name': _('Registrar devolución'),
            'res_model': 'it.assignment.return',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_assignment_id': self.id},
        }

    def _apply_return(self, condition='ok', notes=False, date_return=False):
        """Cierra la asignación y deja el equipo en el estado que corresponde."""
        now = fields.Datetime.now()

        for assignment in self:
            if assignment.state != 'active':
                raise UserError(_(
                    'Solo se pueden devolver asignaciones entregadas.'
                ))

            assignment.write({
                'state': 'returned',
                'date_return': date_return or assignment.date_return or now,
                'return_condition': condition,
                'notes': '\n'.join(filter(None, [assignment.notes, notes])),
            })

            asset = assignment.asset_id
            if asset:
                asset.write({
                    'state': RETURN_CONDITION_TO_ASSET_STATE.get(
                        condition, 'available'
                    ),
                })

            # Lo que va a granel y se prestaba vuelve al stock, salvo que
            # haya vuelto roto o no haya vuelto.
            if condition == 'ok':
                assignment.catalog_id.restore_stock()

    def action_return(self):
        """Devolución rápida, sin wizard: asume que el equipo vuelve bien."""
        self._apply_return(condition='ok')

    def action_cancel(self):
        for assignment in self:
            if assignment.state in CLOSED_STATES:
                raise UserError(_(
                    'La asignación %s ya está cerrada.'
                ) % assignment.name)

            # Cancelar una entrega ya hecha liberaría el equipo sin dejar
            # registro de en qué condición volvió. Para eso está la devolución.
            if assignment.state == 'active':
                raise UserError(_(
                    'La asignación %s ya fue entregada. Registrá la devolución '
                    'en lugar de cancelarla, así queda asentado en qué '
                    'condición volvió el equipo.'
                ) % assignment.name)

        # Una reserva cancelada devuelve al stock lo que había apartado, sea
        # consumible o no: nunca llegó a entregarse.
        for assignment in self:
            if assignment.state == 'reserved':
                assignment.catalog_id.restore_stock(force=True)

        self.write({
            'state': 'cancelled',
            'date_return': fields.Datetime.now(),
        })

    def action_create_kit(self):
        """Arma una plantilla de kit con las asignaciones seleccionadas.

        Es la salida para todo lo que ya se cargó a mano: en vez de volver a
        escribir la lista, se marcan las seis entregas que se hicieron juntas
        y queda el kit armado para la próxima persona que entre.
        """
        if not self:
            raise UserError(_(
                'Elegí las asignaciones que forman el kit.'
            ))

        cantidades = {}

        for assignment in self:
            catalog = assignment.catalog_id
            cantidades[catalog] = cantidades.get(catalog, 0) + 1

        # El nombre del kit es único: si ya hay uno igual se numera, en vez
        # de fallar con un error de base de datos.
        base = _('Kit de %s') % (
            self[0].holder_name or fields.Date.context_today(self)
        )
        nombre = base
        intento = 1

        while self.env['it.kit'].search_count([('name', '=', nombre)]):
            intento += 1
            nombre = '%s (%s)' % (base, intento)

        kit = self.env['it.kit'].create({
            'name': nombre,
            'note': _('Generado a partir de %s entregas ya registradas.') % len(self),
            'line_ids': [
                (0, 0, {'catalog_id': catalog.id, 'quantity': cantidad})
                for catalog, cantidad in cantidades.items()
            ],
        })

        return {
            'type': 'ir.actions.act_window',
            'name': _('Kit creado'),
            'res_model': 'it.kit',
            'res_id': kit.id,
            'view_mode': 'form',
        }

    def action_reset_draft(self):
        for assignment in self:
            if assignment.state != 'cancelled':
                raise UserError(_(
                    'Solo se pueden volver a borrador las asignaciones '
                    'canceladas.'
                ))

        self.write({
            'state': 'draft',
            'date_reserved': False,
            'date_assign': False,
            'date_return': False,
            'return_condition': False,
        })
