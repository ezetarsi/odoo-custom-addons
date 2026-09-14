# -*- coding: utf-8 -*-

import logging

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.fields import Domain

from .constants import ASSET_LOCATIONS, ASSET_STORAGE_TYPES, NOTIFY_HOLDER

LIVE_ASSIGNMENT_STATES = ('reserved', 'active')

_logger = logging.getLogger(__name__)

NAME_UNIQUE_INDEX = 'it_asset_name_unique_ci'
HOSTNAME_UNIQUE_INDEX = 'it_asset_hostname_unique_ci'


class ItAsset(models.Model):
    _name = 'it.asset'
    _description = 'Equipo IT'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    # Habilita _has_cycle() sobre parent_asset_id: sin esto se podría
    # montar un disco dentro de sí mismo.
    _parent_name = 'parent_asset_id'
    _order = 'name'

    name = fields.Char(
        string='Etiqueta',
        required=True,
        tracking=True,
        help='La escribís vos: el hostname de la máquina, un código interno, '
             'lo que uses en tu inventario. No se genera sola y no puede '
             'repetirse.'
    )

    catalog_id = fields.Many2one(
        'it.catalog',
        string='Producto',
        required=True,
        tracking=True,
        index=True,
        domain=[('requires_asset', '=', True)],
        help='Qué es este equipo. Solo aparecen los productos del catálogo '
             'marcados como «se entrega un equipo físico».'
    )

    serial_number = fields.Char(
        string='Número de serie / IMEI',
        copy=False,
        tracking=True,
        index=True
    )

    hostname = fields.Char(
        string='Hostname',
        copy=False,
        tracking=True,
        index=True,
        help='El nombre con el que la máquina se ve en la red. Opcional: un '
             'monitor o un cable no tienen. Si lo cargás tiene que ser único, '
             'porque dos equipos con el mismo hostname se pisan.'
    )

    phone_line = fields.Char(
        string='Línea',
        copy=False,
        tracking=True,
        help='Número de la línea, para celulares. Sale en el acta y en el '
             'aviso de entrega.'
    )

    # --- Ficha técnica del aparato --------------------------------------
    # Va en la unidad y no en el catálogo a propósito: dos notebooks del mismo
    # modelo dejan de ser iguales apenas a una le suman memoria o le cambian
    # el disco, y lo que hace falta saber es qué tiene ésta.
    #
    # No todos los campos aplican a todo: la clase de aparato del catálogo
    # decide cuáles se muestran. A un celular no se le pide placa de video, a
    # una CPU de escritorio no se le pide pantalla.
    cpu = fields.Char(
        string='Procesador',
        tracking=True,
        help='Tal como lo reporta el aparato. Ej: Intel Core i5-1135G7, '
             'Snapdragon 8 Gen 2, Apple M2.'
    )

    ram_gb = fields.Integer(
        string='Memoria RAM (GB)',
        tracking=True
    )

    storage_type = fields.Selection(
        ASSET_STORAGE_TYPES,
        string='Tipo de disco',
        tracking=True
    )

    storage_gb = fields.Integer(
        string='Almacenamiento (GB)',
        tracking=True,
        help='Siempre en GB, aunque sea de 1 TB: son 1024 GB. En el resumen y '
             'en el correo se muestra en TB cuando la cuenta da justo. En un '
             'celular es la memoria del equipo, la de 128 o 256.'
    )

    gpu = fields.Char(
        string='Placa de video',
        tracking=True,
        help='Solo si tiene una dedicada. La integrada del procesador no hace '
             'falta cargarla.'
    )

    operating_system = fields.Char(
        string='Sistema operativo',
        tracking=True,
        help='Ej: Windows 11 Pro, Ubuntu 22.04, Android 14, iOS 17.'
    )

    # Sin tracking: la pantalla y su resolución no cambian sin que cambie el
    # aparato entero.
    screen_size = fields.Float(
        string='Pantalla (pulgadas)',
        digits=(3, 1)
    )

    resolution = fields.Char(
        string='Resolución',
        help='Ej: 1920 x 1080, 2560 x 1440.'
    )

    battery = fields.Char(
        string='Batería',
        tracking=True,
        help='Lo que diga el aparato: 5000 mAh en un celular, 45 Wh en una '
             'notebook. Si se cambió por una nueva, queda registrado abajo.'
    )

    mac_address = fields.Char(
        string='Dirección MAC',
        copy=False,
        tracking=True,
        help='La de la placa de red, para el alta en la red y en el wifi.'
    )

    spec_summary = fields.Char(
        string='Ficha técnica',
        compute='_compute_spec_summary',
        store=True,
        help='La ficha en una línea, para listados y búsquedas.'
    )

    specs_loaded = fields.Boolean(
        string='Ficha técnica cargada',
        compute='_compute_spec_summary',
        store=True
    )

    # --- Ciclo de vida propio del equipo -------------------------------
    # «Asignado» no vive acá a propósito: no es un estado del equipo, es la
    # existencia de una asignación viva. Ver availability_status.
    state = fields.Selection([
        ('draft', 'Sin preparar'),
        ('available', 'Disponible'),
        ('maintenance', 'En mantenimiento'),
        ('lost', 'Perdido'),
        ('retired', 'Dado de baja'),
    ], string='Estado del equipo', default='available', required=True,
        tracking=True,
        help='En qué condición está el equipo, independientemente de quién lo '
             'tenga. «Sin preparar» es el que llegó pero todavía no se puede '
             'entregar.')

    # --- Tenencia, derivada de la asignación viva ----------------------
    current_assignment_id = fields.Many2one(
        'it.assignment',
        string='Asignación vigente',
        compute='_compute_current_assignment',
        store=True,
        index=True
    )

    employee_id = fields.Many2one(
        'hr.employee',
        string='Empleado asignado',
        related='current_assignment_id.employee_id',
        store=True,
        index=True
    )

    user_id = fields.Many2one(
        'res.users',
        string='Usuario asignado',
        related='current_assignment_id.user_id',
        store=True,
        index=True
    )

    is_available = fields.Boolean(
        string='Disponible para asignar',
        compute='_compute_current_assignment',
        store=True
    )

    # Solo para listas, kanban y agrupaciones. En el formulario no se muestra:
    # tener dos desplegables que dicen «Disponible» es lo que confunde.
    availability_status = fields.Selection([
        ('draft', 'Sin preparar'),
        ('available', 'Disponible'),
        ('assigned', 'Entregado'),
        ('installed', 'Va con otro equipo'),
        ('internal', 'En uso interno'),
        ('maintenance', 'En mantenimiento'),
        ('lost', 'Perdido'),
        ('retired', 'Dado de baja'),
    ], string='Situación', compute='_compute_current_assignment', store=True,
        help='Resumen para listados: cruza el estado del equipo con si lo '
             'tiene alguien, si está montado en otro o si es de uso interno.')

    assignment_ids = fields.One2many(
        'it.assignment',
        'asset_id',
        string='Historial de asignaciones'
    )

    # --- Componentes montados adentro -----------------------------------
    parent_asset_id = fields.Many2one(
        'it.asset',
        string='Va con el equipo',
        index=True,
        ondelete='set null',
        tracking=True,
        help='Dejalo vacío si es un equipo suelto. Si va con otro —un disco '
             'montado adentro, el cargador de esa notebook— elegí cuál: pasa '
             'a acompañarlo, lo tiene quien tenga ese equipo y sale en su '
             'acta de entrega.\n'
             'Usalo solo para lo que tiene número de serie propio. Los '
             'cargadores que se llevan a granel no se cuelgan de acá: se '
             'declaran como accesorio en el producto del catálogo.'
    )

    component_ids = fields.One2many(
        'it.asset',
        'parent_asset_id',
        string='Componentes y accesorios'
    )

    component_count = fields.Integer(
        string='Componentes y accesorios',
        compute='_compute_component_count'
    )

    usage = fields.Selection(
        related='catalog_id.usage',
        string='Para quién es',
        store=True
    )

    # Almacenados: la ficha técnica muestra unos campos u otros según qué
    # aparato sea, y el filtro de «sin ficha cargada» necesita poder buscarlo.
    device_type = fields.Selection(
        related='catalog_id.device_type',
        string='Clase de aparato',
        store=True,
        index=True
    )

    has_tech_specs = fields.Boolean(
        related='catalog_id.has_tech_specs',
        string='Lleva ficha técnica',
        store=True
    )

    location = fields.Selection(
        ASSET_LOCATIONS,
        string='Ubicación',
        tracking=True,
        help='Dónde está guardado físicamente. Para lo de uso interno —un '
             'switch, una patchera— es el dato principal, ya que no se le '
             'entrega a nadie.'
    )

    area_id = fields.Many2one(
        'it.area',
        string='Área asignada',
        related='current_assignment_id.area_id',
        store=True,
        index=True
    )

    purchase_date = fields.Date(
        string='Fecha de compra'
    )

    cost = fields.Float(
        string='Costo de compra'
    )

    warranty_end = fields.Date(
        string='Fin de garantía',
        compute='_compute_warranty_end',
        store=True,
        readonly=False,
        help='Se calcula desde la fecha de alta y los meses de garantía del '
             'producto. Se puede pisar a mano.'
    )

    notes = fields.Text(
        string='Notas'
    )

    active = fields.Boolean(
        string='Activo',
        default=True
    )

    # v19: reemplaza a _sql_constraints. El atributo conserva el nombre para
    # que la restricción en la base siga siendo it_asset_serial_number_unique.
    _serial_number_unique = models.Constraint(
        'unique(serial_number)',
        'El número de serie / IMEI ya existe en otra unidad.',
    )

    def init(self):
        """Etiqueta y hostname únicos sin distinguir mayúsculas.

        unique() de Postgres sí distingue mayúsculas, y acá «PC-01» y «pc-01»
        tienen que chocar igual. Por eso van como índices de expresión y no
        como models.Constraint.
        """
        self.env.create_ci_index(NAME_UNIQUE_INDEX, 'name', 'etiquetas')
        self.env.create_ci_index(
            HOSTNAME_UNIQUE_INDEX, 'hostname', 'hostnames', skip_empty=True
        )
        self._normalize_locations()
        self._clean_holder_followers()

    def _clean_holder_followers(self):
        """Saca al empleado de los seguidores de su propio equipo.

        Ver NOTIFY_HOLDER: desactivar la suscripción automática solo vale de
        acá en adelante, así que a quien ya quedó siguiendo un equipo hay que
        bajarlo. Se borra solo el seguidor que puso Odoo por `user_id`.
        """
        if NOTIFY_HOLDER:
            return

        self.env.cr.execute(
            """
            DELETE FROM mail_followers f
             USING it_asset a, res_users u
             WHERE f.res_model = 'it.asset'
               AND f.res_id = a.id
               AND a.user_id = u.id
               AND f.partner_id = u.partner_id
            """
        )

        if self.env.cr.rowcount:
            _logger.info(
                'it.asset: %s empleados dejaron de seguir su propio equipo y '
                'ya no reciben los avisos de Odoo.', self.env.cr.rowcount,
            )

    def _message_auto_subscribe_followers(self, updated_values,
                                          default_subtype_ids):
        """El equipo no tiene responsable: tiene alguien que lo usa.

        Hoy `user_id` acá no lleva tracking y mail.thread solo mira los que
        sí lo llevan, así que esto no cambia nada todavía. Está para que el
        día que alguien le ponga tracking —para ver en el historial quién lo
        tuvo— no empiecen a salir correos «Ha sido asignado a…» sin que nadie
        lo haya pedido. Ver NOTIFY_HOLDER en constants.py.
        """
        if NOTIFY_HOLDER:
            return super()._message_auto_subscribe_followers(
                updated_values, default_subtype_ids
            )

        return []

    def _normalize_locations(self):
        """La ubicación pasó de texto libre a lista de sedes.

        Lo que ya estaba cargado como «LAVALLE» o «Lavalle» tiene que quedar
        con la clave nueva; si no, el campo se ve vacío y parece que se
        perdió el dato.
        """
        for key, label in ASSET_LOCATIONS:
            self.env.cr.execute(
                """
                UPDATE it_asset
                   SET location = %s
                 WHERE location IS NOT NULL
                   AND location != %s
                   AND lower(trim(location)) = %s
                """,
                (key, key, label.lower()),
            )

            if self.env.cr.rowcount:
                _logger.info(
                    'it.asset: %s equipos con ubicación «%s» normalizados.',
                    self.env.cr.rowcount, label,
                )

        # Lo que no coincide con ninguna sede se limpia: dejarlo rompería el
        # selector, que solo acepta las claves conocidas.
        self.env.cr.execute(
            "UPDATE it_asset SET location = NULL WHERE location NOT IN %s",
            (tuple(key for key, _label in ASSET_LOCATIONS),),
        )

        if self.env.cr.rowcount:
            _logger.warning(
                'it.asset: %s equipos tenían una ubicación que no es ninguna '
                'de las sedes conocidas y quedaron sin sede.',
                self.env.cr.rowcount,
            )

    def _create_ci_index(self, index_name, column, label, skip_empty=False):
        """Índice único sobre lower(columna), si los datos lo permiten.

        `skip_empty` deja fuera los vacíos: no todos los equipos tienen
        hostname y varios NULL no pueden chocar entre sí.
        """
        self.env.cr.execute(
            "SELECT 1 FROM pg_indexes WHERE indexname = %s", (index_name,)
        )
        if self.env.cr.fetchone():
            return

        where = "WHERE %s IS NOT NULL AND %s != ''" % (column, column)

        self.env.cr.execute(
            """
            SELECT lower({col}), count(*)
              FROM it_asset
              {where}
          GROUP BY lower({col})
            HAVING count(*) > 1
            """.format(col=column, where=where if skip_empty else '')
        )
        duplicates = self.env.cr.fetchall()

        if duplicates:
            _logger.error(
                'it.asset: no se pudo crear el índice único de %s porque hay '
                'equipos repetidos (sin importar mayúsculas): %s. Corregilos y '
                'volvé a actualizar el módulo.',
                label,
                ', '.join(str(value) for value, _count in duplicates),
            )
            return

        self.env.cr.execute(
            'CREATE UNIQUE INDEX {name} ON it_asset (lower({col})) {where}'.format(
                name=index_name, col=column, where=where if skip_empty else ''
            )
        )

    @api.constrains('name')
    def _check_name_unique(self):
        """Chequeo amable antes del índice: un mensaje entendible en vez de
        un error de base de datos."""
        for asset in self:
            if not asset.name:
                continue

            duplicate = self.search([
                ('id', '!=', asset.id),
                ('name', '=ilike', asset.name),
            ], limit=1)

            if duplicate:
                raise ValidationError(_(
                    'Ya existe otro equipo con la etiqueta «%(name)s»: '
                    '%(other)s.'
                ) % {'name': asset.name, 'other': duplicate.display_name})

    @api.constrains('hostname')
    def _check_hostname_unique(self):
        for asset in self:
            if not asset.hostname:
                continue

            duplicate = self.search([
                ('id', '!=', asset.id),
                ('hostname', '=ilike', asset.hostname),
            ], limit=1)

            if duplicate:
                raise ValidationError(_(
                    'Ya hay otro equipo con el hostname «%(hostname)s»: '
                    '%(other)s. Dos máquinas con el mismo nombre se pisan '
                    'en la red.'
                ) % {
                    'hostname': asset.hostname,
                    'other': duplicate.display_name,
                })

    @api.constrains('parent_asset_id')
    def _check_component_recursion(self):
        for asset in self:
            if asset.parent_asset_id == asset:
                raise ValidationError(
                    _('Un equipo no se puede montar dentro de sí mismo.')
                )

        if self._has_cycle():
            raise ValidationError(_(
                'Los componentes no pueden formar un círculo: revisá en qué '
                'equipo montaste cada uno.'
            ))

    @api.constrains('parent_asset_id', 'assignment_ids')
    def _check_component_not_assigned(self):
        """Lo que va con un equipo no se entrega por su cuenta."""
        for asset in self:
            if not asset.parent_asset_id:
                continue

            propias = asset.assignment_ids.filtered(
                lambda a: a.state in LIVE_ASSIGNMENT_STATES
            )

            if propias:
                raise ValidationError(_(
                    'El equipo %(asset)s está entregado por su cuenta, así que '
                    'no se puede colgar de %(parent)s. Registrá primero la '
                    'devolución.'
                ) % {
                    'asset': asset.display_name,
                    'parent': asset.parent_asset_id.display_name,
                })

    @api.depends('component_ids')
    def _compute_component_count(self):
        for asset in self:
            asset.component_count = len(asset.component_ids)

    @api.depends('state', 'assignment_ids.state', 'catalog_id.usage',
                 'parent_asset_id', 'parent_asset_id.current_assignment_id')
    def _compute_current_assignment(self):
        for asset in self:
            # Un componente lo tiene quien tenga el equipo donde está montado:
            # el disco de la notebook de Juan lo tiene Juan, sin que nadie
            # registre una entrega aparte.
            if asset.parent_asset_id:
                asset.current_assignment_id = (
                    asset.parent_asset_id.current_assignment_id
                )
                asset.is_available = False
                asset.availability_status = (
                    asset.state
                    if asset.state in ('lost', 'retired')
                    else 'installed'
                )
                continue

            live = asset.assignment_ids.filtered(
                lambda a: a.state in LIVE_ASSIGNMENT_STATES
            )[:1]

            asset.current_assignment_id = live

            # Lo de uso interno nunca cuenta como disponible para entregar:
            # si contara, el stock de lo que sí se entrega quedaría inflado.
            es_interno = asset.catalog_id.usage == 'internal'

            asset.is_available = (
                asset.state == 'available' and not live and not es_interno
            )

            if asset.state in ('draft', 'lost', 'retired'):
                asset.availability_status = asset.state
            elif live:
                asset.availability_status = 'assigned'
            elif es_interno and asset.state == 'available':
                asset.availability_status = 'internal'
            else:
                asset.availability_status = asset.state

    @api.depends('cpu', 'ram_gb', 'storage_type', 'storage_gb', 'gpu',
                 'screen_size', 'resolution', 'operating_system', 'battery',
                 'mac_address')
    def _compute_spec_summary(self):
        for asset in self:
            partes = asset._spec_parts()

            asset.spec_summary = ' · '.join(partes)
            # Con la MAC sola no hay ficha que mostrar: es un identificador de
            # red, no una característica del aparato.
            asset.specs_loaded = bool(partes) or bool(asset.mac_address)

    def _ram_display(self):
        return _('%s GB') % self.ram_gb if self.ram_gb else ''

    def _storage_display(self):
        """«SSD 512 GB», «1 TB» o «SSD»: lo que haya cargado."""
        etiqueta = dict(ASSET_STORAGE_TYPES).get(self.storage_type, '')

        if not self.storage_gb:
            return etiqueta

        # 1024 GB es «1 TB» para cualquiera; 1500 GB se deja en GB para no
        # mostrar un 1,46 TB que nadie escribió.
        if self.storage_gb >= 1024 and not self.storage_gb % 1024:
            tamano = _('%s TB') % (self.storage_gb // 1024)
        else:
            tamano = _('%s GB') % self.storage_gb

        return '%s %s' % (etiqueta, tamano) if etiqueta else tamano

    def _screen_display(self):
        if not self.screen_size:
            return ''

        # 15.6" y 14", no 14.0".
        return '%s"' % ('%.1f' % self.screen_size).rstrip('0').rstrip('.')

    def _spec_parts(self):
        """La ficha en corto y sin etiquetas, para el resumen de una línea."""
        self.ensure_one()

        ram = self._ram_display()

        return [parte for parte in (
            self.cpu,
            _('%s RAM') % ram if ram else '',
            self._storage_display(),
            self.gpu,
            self._screen_display(),
            self.resolution,
            self.operating_system,
        ) if parte]

    def spec_lines(self):
        """(etiqueta, valor) de cada dato cargado de la ficha técnica.

        Público porque lo usa el aviso de entrega: si el formato se escribiera
        en la plantilla, «1 TB» y «15.6"» habría que repetirlos en cada
        plantilla que muestre un equipo y una de las copias quedaría vieja.

        No hace falta filtrar por clase de aparato: los campos que no aplican
        no se muestran en la ficha, así que llegan vacíos y se caen solos.
        """
        self.ensure_one()

        lineas = [
            (_('Procesador'), self.cpu),
            (_('Memoria'), self._ram_display()),
            (_('Almacenamiento'), self._storage_display()),
            (_('Placa de video'), self.gpu),
            (_('Pantalla'), self._screen_display()),
            (_('Resolución'), self.resolution),
            (_('Sistema operativo'), self.operating_system),
            (_('Batería'), self.battery),
            (_('Dirección MAC'), self.mac_address),
        ]

        return [(etiqueta, valor) for etiqueta, valor in lineas if valor]

    @api.constrains('ram_gb', 'storage_gb', 'screen_size')
    def _check_specs(self):
        for asset in self:
            if asset.ram_gb < 0 or asset.storage_gb < 0 or asset.screen_size < 0:
                raise ValidationError(_(
                    'La ficha técnica de %s no puede tener números negativos.'
                ) % asset.display_name)

    @api.depends('purchase_date', 'catalog_id.warranty_months')
    def _compute_warranty_end(self):
        for asset in self:
            months = asset.catalog_id.warranty_months

            if asset.purchase_date and months:
                asset.warranty_end = asset.purchase_date + relativedelta(
                    months=months
                )
            else:
                # readonly=False: si no hay con qué calcular, se respeta lo
                # que se haya cargado a mano.
                asset.warranty_end = asset.warranty_end

    @api.depends('name', 'hostname', 'catalog_id.name', 'serial_number')
    def _compute_display_name(self):
        """«DESKTOP-LAVALLE-01 · Notebook Lenovo T14 · S/N 4XR8891».

        Sin esto, elegir equipo en una asignación es elegir entre etiquetas
        sueltas que no dicen qué modelo son.
        """
        for asset in self:
            parts = [asset.name or '']

            # El hostname es lo que el técnico tiene en la cabeza cuando
            # busca una máquina, así que va antes que el modelo.
            if asset.hostname and asset.hostname != asset.name:
                parts.append(asset.hostname)
            if asset.catalog_id:
                parts.append(asset.catalog_id.name)
            if asset.serial_number:
                parts.append('S/N %s' % asset.serial_number)

            asset.display_name = ' · '.join(parts)

    @api.model
    def _search_display_name(self, operator, value):
        """Busca también por hostname, número de serie y modelo.

        v19: reemplaza al override de _name_search, que ya no se invoca.
        """
        if isinstance(value, str) and value and operator in (
                'ilike', '=ilike', 'like', '=like', '='):
            return Domain.OR(
                Domain(fname, operator, value)
                for fname in ('name', 'hostname', 'serial_number',
                              'catalog_id.name')
            )

        return super()._search_display_name(operator, value)

    def _ensure_not_held(self, action):
        for asset in self:
            if asset.current_assignment_id:
                raise UserError(_(
                    'No se puede %(action)s la unidad %(asset)s: la tiene '
                    '%(holder)s con la asignación %(ref)s. Registrá primero la '
                    'devolución.'
                ) % {
                    'action': action,
                    'asset': asset.name,
                    'holder': asset.employee_id.name or _('un empleado'),
                    'ref': asset.current_assignment_id.name,
                })

    def action_set_available(self):
        self._ensure_not_held(_('poner disponible'))
        self.write({'state': 'available'})

    def action_set_maintenance(self):
        # A propósito no se valida la tenencia: un equipo puede estar en
        # mantenimiento y seguir asignado a la misma persona.
        self.write({'state': 'maintenance'})

    def action_set_lost(self):
        self.write({'state': 'lost'})

    def action_set_retired(self):
        self._ensure_not_held(_('retirar'))
        self.write({'state': 'retired'})

    def action_open_assignments(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Historial de %s') % self.name,
            'res_model': 'it.assignment',
            'view_mode': 'list,form',
            'domain': [('asset_id', '=', self.id)],
        }

    # ------------------------------------------------------------------
    # Cron
    # ------------------------------------------------------------------
    @api.model
    def _cron_warranty_reminder(self, days=30):
        """Avisa de las garantías que vencen dentro de los próximos días.

        Una garantía se descubre tarde o no se descubre: para cuando el
        equipo falla, ya venció. El aviso va como actividad al responsable
        del equipo que lo tiene, o al del área si no está asignado.
        """
        today = fields.Date.context_today(self)
        limit = today + relativedelta(days=days)

        assets = self.search([
            ('warranty_end', '!=', False),
            ('warranty_end', '>=', today),
            ('warranty_end', '<=', limit),
            ('state', 'in', ('available', 'maintenance')),
        ])

        if not assets:
            return

        activity_type = self.env.ref(
            'mail.mail_activity_data_todo', raise_if_not_found=False
        )
        fallback = self.env['it.team'].search([], limit=1).leader_id

        for asset in assets:
            # Sin duplicar: si ya hay una actividad viva sobre este equipo,
            # el cron no vuelve a insistir todos los días.
            if asset.activity_ids.filtered(
                    lambda a: a.activity_type_id == activity_type):
                continue

            # Mientras el empleado no reciba avisos, la garantía por vencer es
            # asunto de IT y no suyo: una actividad a su nombre le llegaría
            # por correo igual. Ver NOTIFY_HOLDER en constants.py.
            if NOTIFY_HOLDER:
                responsible = asset.user_id or fallback or self.env.user
            else:
                responsible = fallback or self.env.user

            asset.activity_schedule(
                act_type_xmlid='mail.mail_activity_data_todo',
                date_deadline=asset.warranty_end,
                user_id=responsible.id,
                summary=_('Garantía por vencer: %s') % asset.name,
                note=_('La garantía de %(asset)s vence el %(date)s.') % {
                    'asset': asset.display_name,
                    'date': asset.warranty_end,
                },
            )
