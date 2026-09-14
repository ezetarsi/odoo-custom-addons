# -*- coding: utf-8 -*-

import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

_logger = logging.getLogger(__name__)

from .constants import (
    ASSET_LOCATIONS,
    ASSET_TRACKING,
    CATALOG_TYPES,
    CATALOG_USAGE,
    DEFAULT_TRACKING_BY_TYPE,
    DEVICE_TYPES,
    DEVICE_TYPES_WITH_SPECS,
)


class ItCatalog(models.Model):
    """Qué existe como concepto: una fila por modelo o servicio.

    «Notebook Lenovo T14» va una sola vez por más que haya veinte en el
    depósito. Las veinte viven en it.asset.
    """

    _name = 'it.catalog'
    _description = 'Artículo del catálogo IT'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'name'

    name = fields.Char(
        string='Nombre',
        required=True,
        tracking=True
    )

    image_128 = fields.Image(
        string='Imagen',
        max_width=128,
        max_height=128
    )

    type = fields.Selection(
        CATALOG_TYPES,
        string='Tipo',
        required=True,
        default='product',
        tracking=True
    )

    category_id = fields.Many2one(
        'it.category',
        string='Categoría',
        tracking=True
    )

    description = fields.Text(
        string='Descripción'
    )

    brand = fields.Char(
        string='Marca'
    )

    model_name = fields.Char(
        string='Modelo del fabricante'
    )

    device_type = fields.Selection(
        DEVICE_TYPES,
        string='Clase de aparato',
        tracking=True,
        help='Qué es como aparato, más allá del tipo de artículo. Define qué '
             'ficha técnica se le puede cargar a cada unidad: a un celular se '
             'le pregunta la batería, a una notebook la placa de video, y a un '
             'teclado no se le pregunta nada.'
    )

    has_tech_specs = fields.Boolean(
        string='Lleva ficha técnica',
        compute='_compute_has_tech_specs',
        store=True
    )

    # --- Lo que siempre sale junto -------------------------------------
    # El cargador de la notebook es un producto aparte: tiene su propio
    # stock, se pierde solo, se reemplaza solo y a veces se entrega suelto
    # como repuesto. Meterlo como un campo de la notebook sería no poder
    # contar cuántos quedan. Lo que hace falta no es fusionarlos, es que al
    # entregar la notebook el cargador salga sin que nadie se acuerde.
    accessory_ids = fields.Many2many(
        'it.catalog',
        'it_catalog_accessory_rel',
        'catalog_id',
        'accessory_id',
        string='Se entrega junto con',
        domain=[('usage', '=', 'user')],
        help='Lo que siempre acompaña a esto: el cargador de la notebook, la '
             'funda de la tablet. Al cargar este producto en una entrega, sus '
             'accesorios se agregan solos como líneas aparte y se pueden '
             'sacar si en ese caso no van.'
    )

    accessory_of_ids = fields.Many2many(
        'it.catalog',
        'it_catalog_accessory_rel',
        'accessory_id',
        'catalog_id',
        string='Acompaña a'
    )

    # --- Datos del modelo, no de cada unidad ----------------------------
    # Un cargador de 65 W con ficha de 65 W por unidad sería cargar el mismo
    # dato cincuenta veces. Van acá, y valen para todas sus unidades.
    power_watts = fields.Integer(
        string='Potencia (W)',
        help='Los watts que entrega. Es lo que decide si sirve para una '
             'notebook o no: uno de 45 W no alimenta una de 90 W.'
    )

    connector = fields.Char(
        string='Conector',
        help='Ej: USB-C, barril 4.5 mm, MagSafe. Dos cargadores de la misma '
             'potencia no son intercambiables si el enchufe es distinto.'
    )

    spec_summary = fields.Char(
        string='Ficha del modelo',
        compute='_compute_spec_summary',
        store=True,
        help='Los datos del modelo en una línea. Sale en el aviso de entrega '
             'de lo que no lleva ficha por unidad.'
    )

    # --- Los tres ejes del inventario ----------------------------------
    tracking = fields.Selection(
        ASSET_TRACKING,
        string='Cómo se rastrea',
        required=True,
        default='serial',
        tracking=True,
        help='Uno por uno: cada unidad tiene su ficha, su etiqueta y su '
             'garantía (una notebook, un monitor, un disco).\n'
             'Solo cantidad: el catálogo lleva cuántos quedan y no hay ficha '
             'por unidad (cables, cargadores, adaptadores).\n'
             'No es algo físico: se controla por puestos (licencias, accesos, '
             'servicios).'
    )

    usage = fields.Selection(
        CATALOG_USAGE,
        string='Para quién es',
        required=True,
        default='user',
        tracking=True,
        help='De uso interno: infraestructura que no se le entrega a nadie y '
             'vive en una sede (switches, patcheras, cable de red por '
             'metro). No aparece en el portal ni se puede asignar a un '
             'empleado.'
    )

    is_consumable = fields.Boolean(
        string='Se consume al entregar',
        tracking=True,
        help='Lo que se entrega y no vuelve: un cable, un cargador. Descuenta '
             'del stock y no ofrece devolución. Lo que sí vuelve —un monitor, '
             'unos auriculares— dejalo desmarcado.'
    )

    # Derivado de `tracking`: lo conserva todo el código que ya lo usaba
    # (el dominio de los equipos, la validación de asignaciones, el portal).
    requires_asset = fields.Boolean(
        string='Se entrega un equipo con ficha propia',
        compute='_compute_requires_asset',
        store=True
    )

    # --- Stock de lo que va a granel ------------------------------------
    stock_qty = fields.Integer(
        string='Stock actual',
        tracking=True,
        help='Cuántos quedan. Se descuenta solo al entregar y se repone '
             'editando este número. Cada cambio queda registrado abajo.'
    )

    stock_min = fields.Integer(
        string='Stock mínimo',
        help='Cuando el stock llega a este número, el artículo aparece '
             'marcado como «por reponer». Cero desactiva el aviso.'
    )

    stock_low = fields.Boolean(
        string='Por reponer',
        compute='_compute_stock_low',
        store=True
    )

    # Cuántas hay, sin importar cómo se lleve la cuenta.
    #
    # `stock_qty` es el número que se carga a mano y solo aplica a lo que va a
    # granel: en una notebook queda en cero para siempre y en el listado
    # parecía que no había ninguna, cuando en realidad había cuatro con su
    # ficha cada una. Esto unifica las dos formas de contar en una sola
    # columna que dice la verdad para cualquier fila.
    stock_on_hand = fields.Integer(
        string='Stock',
        compute='_compute_counts',
        store=True,
        help='Cuántas unidades hay. Lo que va uno por uno se cuenta solo: son '
             'las fichas que existen y siguen siendo tuyas, estén libres o en '
             'manos de alguien; las perdidas y las dadas de baja no suman. Lo '
             'que va a granel muestra el «Stock actual» que se lleva a mano. '
             'Las licencias y accesos no tienen stock: se controlan por '
             'puestos.'
    )

    location = fields.Selection(
        ASSET_LOCATIONS,
        string='Sede',
        tracking=True,
        help='Dónde está guardado este stock. Lo que se lleva a granel no '
             'tiene ficha por unidad, así que la sede va acá: es el único '
             'lugar donde queda escrito adónde ir a buscarlo.'
    )

    seats = fields.Integer(
        string='Puestos contratados',
        default=0,
        help='Cuántas personas pueden tenerlo a la vez. Cero significa sin '
             'límite.'
    )

    seats_used = fields.Integer(
        string='Puestos en uso',
        compute='_compute_counts',
        store=True
    )

    seats_free = fields.Integer(
        string='Puestos libres',
        compute='_compute_counts',
        store=True
    )

    cost = fields.Float(
        string='Costo de referencia',
        help='Valor orientativo para dimensionar lo entregado. No contable.'
    )

    warranty_months = fields.Integer(
        string='Garantía (meses)'
    )

    active = fields.Boolean(
        string='Activo',
        default=True
    )

    asset_ids = fields.One2many(
        'it.asset',
        'catalog_id',
        string='Equipos'
    )

    assignment_ids = fields.One2many(
        'it.assignment',
        'catalog_id',
        string='Asignaciones'
    )

    # Almacenados a propósito: así se pueden filtrar, agrupar y ordenar. Un
    # compute sin store no se puede usar en un dominio de búsqueda.
    asset_count = fields.Integer(
        string='Equipos en total',
        compute='_compute_counts',
        store=True
    )

    available_count = fields.Integer(
        string='Libres para entregar',
        compute='_compute_counts',
        store=True
    )

    assigned_count = fields.Integer(
        string='En manos de alguien',
        compute='_compute_counts',
        store=True
    )

    assignment_count = fields.Integer(
        string='Entregas vigentes',
        compute='_compute_counts',
        store=True
    )

    def init(self):
        """Los artículos que ya existen conservan su comportamiento.

        `tracking` es una columna nueva: sin esto, todos tomarían el valor
        por defecto y una licencia pasaría de golpe a exigir ficha por unidad.
        Se siembra desde lo que cada uno tenía configurado.
        """
        self.env.cr.execute(
            """
            UPDATE it_catalog
               SET tracking = CASE WHEN requires_asset THEN 'serial'
                                   ELSE 'none' END
             WHERE tracking IS NULL
            """
        )

        if self.env.cr.rowcount:
            _logger.info(
                'it.catalog: %s artículos tomaron su rastreo desde la '
                'configuración anterior.', self.env.cr.rowcount,
            )

        self._seed_device_types()

    # Palabras que delatan qué es cada cosa. El orden importa: «Notebook con
    # SSD» es una notebook, no un disco, y por eso las computadoras se buscan
    # antes que los componentes.
    DEVICE_TYPE_HINTS = [
        ('notebook', ('notebook', 'laptop', 'portátil', 'portatil', 'macbook')),
        ('desktop', ('cpu', 'desktop', 'escritorio', 'torre', 'all in one',
                     'all-in-one')),
        ('server', ('servidor', 'server', 'nas')),
        ('tablet', ('tablet', 'ipad')),
        ('phone', ('celular', 'smartphone', 'teléfono', 'telefono', 'iphone',
                   'móvil', 'movil')),
        ('monitor', ('monitor', 'pantalla')),
        ('printer', ('impresora', 'multifunción', 'multifuncion', 'escáner',
                     'escaner', 'scanner')),
        ('network', ('switch', 'router', 'access point', 'firewall', 'módem',
                     'modem', 'patchera')),
        ('component', ('disco', ' ssd', ' hdd', 'memoria', ' ram',
                       'placa de video', 'fuente')),
        ('peripheral', ('teclado', 'mouse', 'auricular', 'headset', 'webcam',
                        'parlante', 'cable', 'cargador', 'adaptador', 'dock')),
    ]

    def _seed_device_types(self):
        """Le pone una clase de aparato a lo que ya estaba cargado.

        `device_type` es una columna nueva: sin esto todos los artículos
        quedarían sin clase y la ficha técnica no aparecería en ninguna
        máquina hasta que alguien entrara uno por uno a marcarla. Es una
        adivinanza por el nombre, se corrige a mano y solo toca lo que está
        vacío.
        """
        for device_type, palabras in self.DEVICE_TYPE_HINTS:
            self.env.cr.execute(
                """
                UPDATE it_catalog
                   SET device_type = %s
                 WHERE device_type IS NULL
                   AND tracking = 'serial'
                   AND lower(name) LIKE ANY(%s)
                """,
                (device_type, ['%%%s%%' % palabra for palabra in palabras]),
            )

            if self.env.cr.rowcount:
                _logger.info(
                    'it.catalog: %s artículos quedaron como «%s» por su '
                    'nombre. Revisalos si alguno no corresponde.',
                    self.env.cr.rowcount, device_type,
                )

    @api.depends('device_type')
    def _compute_has_tech_specs(self):
        for record in self:
            record.has_tech_specs = record.device_type in DEVICE_TYPES_WITH_SPECS

    @api.depends('power_watts', 'connector')
    def _compute_spec_summary(self):
        for record in self:
            partes = [
                parte for parte in (
                    _('%s W') % record.power_watts if record.power_watts else '',
                    record.connector,
                ) if parte
            ]

            record.spec_summary = ' · '.join(partes)

    @api.constrains('accessory_ids')
    def _check_accessories(self):
        """Nada se acompaña a sí mismo.

        No se valida más que eso: que el cargador declare a la notebook como
        accesorio suyo es raro pero no rompe nada, y la entrega solo expande
        un nivel.
        """
        for record in self:
            if record in record.accessory_ids:
                raise ValidationError(_(
                    '«%s» no se puede entregar junto consigo mismo.'
                ) % record.display_name)

    @api.depends('tracking')
    def _compute_requires_asset(self):
        for record in self:
            record.requires_asset = record.tracking == 'serial'

    @api.depends('tracking', 'stock_qty', 'stock_min')
    def _compute_stock_low(self):
        for record in self:
            record.stock_low = (
                record.tracking == 'quantity'
                and record.stock_min > 0
                and record.stock_qty <= record.stock_min
            )

    @api.onchange('type')
    def _onchange_type_tracking(self):
        """Sugiere el rastreo según el tipo, sin imponerlo."""
        sugerido = DEFAULT_TRACKING_BY_TYPE.get(self.type)

        if sugerido:
            self.tracking = sugerido

    @api.constrains('tracking', 'usage', 'stock_qty', 'stock_min')
    def _check_stock(self):
        for record in self:
            if record.stock_qty < 0:
                raise ValidationError(
                    _('El stock de «%s» no puede ser negativo.')
                    % record.display_name
                )

            if record.stock_min < 0:
                raise ValidationError(
                    _('El stock mínimo de «%s» no puede ser negativo.')
                    % record.display_name
                )

    def consume_stock(self, quantity=1):
        """Descuenta del stock al entregar algo que va a granel."""
        for record in self:
            if record.tracking != 'quantity':
                continue

            if record.stock_qty < quantity:
                raise UserError(_(
                    'No hay stock suficiente de «%(articulo)s»: quedan '
                    '%(hay)s y hacen falta %(faltan)s.'
                ) % {
                    'articulo': record.display_name,
                    'hay': record.stock_qty,
                    'faltan': quantity,
                })

            record.sudo().stock_qty -= quantity

    def restore_stock(self, quantity=1, force=False):
        """Repone el stock.

        `force` es para lo que se apartó pero nunca llegó a entregarse: ahí
        vuelve al stock aunque sea un consumible, porque no se consumió nada.
        Sin `force` solo vuelve lo que se presta y efectivamente volvió.
        """
        for record in self:
            if record.tracking != 'quantity':
                continue

            if force or not record.is_consumable:
                record.sudo().stock_qty += quantity

    @api.depends('asset_ids.is_available', 'asset_ids.current_assignment_id',
                 'asset_ids.state', 'assignment_ids.state', 'seats',
                 'tracking', 'stock_qty')
    def _compute_counts(self):
        Asset = self.env['it.asset']
        Assignment = self.env['it.assignment']

        # Los registros nuevos todavía no tienen id real: _read_group no los
        # puede consultar, quedan en cero hasta que se guarden.
        stored_ids = [
            record.id for record in self if isinstance(record.id, int)
        ]

        base = [('catalog_id', 'in', stored_ids)]
        totals = self._read_group_map(Asset, base)
        available = self._read_group_map(
            Asset, base + [('is_available', '=', True)])
        assigned = self._read_group_map(
            Asset, base + [('current_assignment_id', '!=', False)])
        # Lo perdido y lo dado de baja sigue teniendo ficha —el historial no
        # se borra— pero ya no es stock: no se puede dar.
        en_mano = self._read_group_map(
            Asset, base + [('state', 'not in', ('lost', 'retired'))])
        live = self._read_group_map(
            Assignment, base + [('state', 'in', ('reserved', 'active'))])

        for record in self:
            record.asset_count = totals.get(record.id, 0)
            record.available_count = available.get(record.id, 0)
            record.assigned_count = assigned.get(record.id, 0)
            record.assignment_count = live.get(record.id, 0)
            record.seats_used = live.get(record.id, 0)
            record.seats_free = (
                max(record.seats - record.seats_used, 0) if record.seats else 0
            )

            if record.tracking == 'serial':
                record.stock_on_hand = en_mano.get(record.id, 0)
            elif record.tracking == 'quantity':
                record.stock_on_hand = record.stock_qty
            else:
                record.stock_on_hand = 0

    @api.model
    def _read_group_map(self, model, domain):
        """Agrupa por catalog_id y devuelve {catalog_id: cantidad}.

        En sudo a propósito: el stock disponible es la misma cifra para todos,
        y sin esto un empleado común vería solo sus propias unidades.
        """
        # v19: read_group público está deprecado; _read_group devuelve tuplas
        # (registro, cantidad).
        data = model.sudo()._read_group(domain, ['catalog_id'], ['__count'])
        return {catalog.id: count for catalog, count in data if catalog}

    @api.constrains('seats')
    def _check_seats(self):
        for record in self:
            if record.seats < 0:
                raise ValidationError(
                    _('La cantidad de puestos no puede ser negativa.')
                )

    def action_open_assets(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Equipos de %s') % self.name,
            'res_model': 'it.asset',
            'view_mode': 'kanban,list,form',
            'domain': [('catalog_id', '=', self.id)],
            'context': {'default_catalog_id': self.id},
        }

    # ------------------------------------------------------------------
    # Panorama
    # ------------------------------------------------------------------
    TYPE_ICONS = {
        'product': 'fa-laptop',
        'license': 'fa-key',
        'access': 'fa-id-card-o',
        'service': 'fa-life-ring',
        'other': 'fa-cube',
    }

    @api.model
    def get_overview_data(self):
        """Qué hay de cada cosa y qué está por faltar.

        Va en Python y no en JS para que las cifras se puedan testear y para
        que el panel no dependa de que el navegador sepa sumar bien.
        """
        buckets = []

        for code, label in CATALOG_TYPES:
            records = self.search([('type', '=', code)])

            if not records:
                continue

            per_unit = records.filtered(lambda r: r.tracking == 'serial')
            bulk = records.filtered(lambda r: r.tracking == 'quantity')
            seated = records.filtered(
                lambda r: r.tracking == 'none' and r.seats
            )

            buckets.append({
                'type': code,
                'label': label,
                'icon': self.TYPE_ICONS.get(code, 'fa-cube'),
                'articles': len(records),
                'internal': len(records.filtered(
                    lambda r: r.usage == 'internal')),
                # Con ficha por unidad
                'has_stock': bool(per_unit),
                'units': sum(per_unit.mapped('asset_count')),
                'available': sum(per_unit.mapped('available_count')),
                'assigned': sum(per_unit.mapped('assigned_count')),
                # A granel
                'has_bulk': bool(bulk),
                'bulk_articles': len(bulk),
                'bulk_qty': sum(bulk.mapped('stock_qty')),
                'bulk_low': len(bulk.filtered('stock_low')),
                # Por puestos
                'has_seats': bool(seated),
                'seats': sum(seated.mapped('seats')),
                'seats_free': sum(seated.mapped('seats_free')),
                'delivered': sum(records.mapped('assignment_count')),
            })

        shortages = self.search([
            '|', '|',
            '&', ('tracking', '=', 'serial'), ('available_count', '=', 0),
            ('stock_low', '=', True),
            '&', '&', ('tracking', '=', 'none'),
            ('seats', '!=', 0), ('seats_free', '=', 0),
        ], limit=12)

        return {
            'buckets': buckets,
            'shortages': [
                {
                    'id': record.id,
                    'name': record.display_name,
                    'type_label': dict(CATALOG_TYPES).get(record.type, ''),
                    'reason': self._shortage_reason(record),
                }
                for record in shortages
            ],
        }

    @api.model
    def _shortage_reason(self, record):
        if record.tracking == 'serial':
            return 'sin equipos libres'

        if record.tracking == 'quantity':
            return 'quedan %s, mínimo %s' % (record.stock_qty, record.stock_min)

        return 'sin puestos libres'

    def action_open_batch_create(self):
        """Alta masiva desde el propio artículo del catálogo.

        Un técnico que recibe diez notebooks tiene que poder cargarlas desde
        acá, no ir a buscar el asistente al menú de Configuración.
        """
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Dar de alta equipos de %s') % self.name,
            'res_model': 'it.asset.batch.create',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_catalog_id': self.id},
        }

    def action_open_assignments(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Asignaciones de %s') % self.name,
            'res_model': 'it.assignment',
            'view_mode': 'list,kanban,form',
            'domain': [('catalog_id', '=', self.id)],
            'context': {
                'default_catalog_id': self.id,
                'search_default_live_assignments': 1,
            },
        }
