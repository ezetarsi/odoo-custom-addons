# -*- coding: utf-8 -*-

import json
import logging

from odoo import _, api, fields, models, SUPERUSER_ID
from odoo.exceptions import UserError, ValidationError
from markupsafe import Markup

from odoo.tools import html_escape
# Odoo 19: `odoo.tools` ya no reexporta el módulo de imágenes.
from odoo.tools.image import image_process

_logger = logging.getLogger(__name__)

# Quién se hace cargo de las solicitudes de compra.
#
# Grupo propio y no el de la app de Compras: administrar órdenes de compra
# y hacerse cargo de estos pedidos son dos cosas distintas, y casi nunca
# las hace la misma gente. Tampoco tiene nada que ver con RR.HH.: el
# pedido lo hace un empleado, pero lo resuelve Compras.
PURCHASE_REQUEST_MANAGER_GROUP = 'hr_enhancement.group_purchase_request_manager'

# A dónde va lo que se compra. Son dos y no cambian, así que la dirección
# no se pregunta en ningún lado: se deduce del destino y se escribe una
# sola vez al pie del aviso.
DESTINATIONS = [
    ('lavalle', 'Lavalle'),
    ('deposito', 'Depósito'),
]

DESTINATION_ADDRESSES = {
    'lavalle': 'Lavalle 2540, Capital Federal',
    'deposito': 'Pellegrini 1101, Dock Sud',
}

# Qué clase de compra es. Las dos terminan en el mismo circuito; lo único
# que cambia es cómo se nombra lo que se pide.
#
# - «no_productiva»: lo que no está en el catálogo. Se escribe con
#   palabras y se pega el link de dónde se vio.
# - «insumo»: lo que sí está. Se elige del catálogo de Odoo, así el pedido
#   nombra el producto exacto y no hay que adivinar cuál era.
PURCHASE_TYPES = [
    ('no_productiva', 'Compra no productiva'),
    ('insumo', 'Compra de insumos'),
]

# Qué se ofrece en el buscador de insumos del portal. Solo lo comprable:
# un producto que la empresa no compra no tiene por qué aparecer en un
# pedido de compra.
PURCHASABLE_PRODUCT_DOMAIN = [('purchase_ok', '=', True)]

# Y, dentro de eso, solo lo que cuelgue de la categoría de insumos.
#
# Va como parámetro y no como constante porque es un id de esta base:
# escrito en el código, una restauración en otra base apuntaría a una
# categoría que no es. El número de acá es solo el que arranca.
INSUMO_CATEGORY_PARAM = 'hr_enhancement.purchase_request_insumo_category_id'

DEFAULT_INSUMO_CATEGORY_ID = 756

# Asunto de todos los avisos del circuito. Es siempre el mismo a propósito:
# así los tres quedan agrupados en la bandeja de quien los recibe, y se
# reconocen de una sin leer el cuerpo.
NOTIFICATION_SUBJECT = 'Solicitud de compra Odoo'

# Lado máximo de las fotos guardadas, en píxeles.
#
# Una foto de celular sale de 3 a 12 MB, y cinco de esas no las manda
# ningún servidor de correo: el aviso quedaría rebotando sin que nadie se
# entere. A 1920 se ve igual para lo que hace falta —mirar qué es— y pesa
# una fracción.
PHOTO_MAX_SIZE = (1920, 1920)


class PurchaseInternalRequestLine(models.Model):
    """Un ítem del pedido: cuántos, qué, y dónde lo vio.

    Los pedidos reales casi nunca son de una sola cosa —una placa SATA y
    dos adaptadores en el mismo mail— y cada ítem tiene su propio link y
    su propia fecha de llegada. Con una descripción sola había que leerla
    entera para saber qué falta y qué ya llegó.
    """

    _name = 'purchase.internal.request.line'
    _description = 'Ítem de una solicitud de compra'
    _order = 'sequence, id'

    request_id = fields.Many2one(
        'purchase.internal.request',
        string='Solicitud',
        required=True,
        ondelete='cascade',
        index=True
    )

    sequence = fields.Integer(
        string='Secuencia',
        default=10
    )

    quantity = fields.Integer(
        string='Cantidad',
        default=1,
        required=True
    )

    # En una compra de insumos el producto sale del catálogo; en una no
    # productiva no existe todavía y se escribe con palabras. `name` se
    # llena en los dos casos —del catálogo o a mano— así el aviso y los
    # listados tienen siempre de dónde leer sin preguntar de qué tipo era.
    product_id = fields.Many2one(
        'product.product',
        string='Producto del catálogo',
        ondelete='restrict',
        help='Solo en las compras de insumos: el producto tal como está '
             'cargado en Odoo.'
    )

    # El desplegable del backend se limita solo, con el mismo criterio que
    # el buscador del portal. Va como campo porque la vista no puede
    # llamar a un método para armar un dominio.
    product_domain = fields.Char(
        compute='_compute_product_domain'
    )

    name = fields.Char(
        string='Producto',
        required=True,
        help='Qué es. En una compra de insumos lo completa el catálogo; en '
             'una compra no productiva se escribe a mano. '
             'Ej. «placa de puertos SATA».'
    )

    url = fields.Char(
        string='Link',
        help='Dónde lo vio: Mercado Libre, la web del proveedor, lo que '
             'sea. Solo tiene sentido en una compra no productiva: un '
             'insumo del catálogo ya se sabe cuál es.'
    )

    # ------------------------------------------------------------------
    # Lo que completa Compras al resolver.
    #
    # Solo cuándo llega: la fecha y, si hace falta, una aclaración. Van por
    # ítem porque cada envío tiene la suya, que es justamente lo que el que
    # pidió quiere saber.
    #
    # La dirección no está acá: siempre es la oficina central, así que se
    # escribe una sola vez al pie del aviso y sale de la configuración.
    # ------------------------------------------------------------------
    delivery_date = fields.Date(
        string='Llega el',
        help='Cuándo llega. Es lo único que hace falta cargar para que el '
             'que pidió sepa a qué atenerse.'
    )

    delivery_note = fields.Char(
        string='Detalle de la entrega',
        help='Aclaración sobre este envío, si hace falta. Ej. «viene en '
             'dos partes» o «retirar en recepción».'
    )

    @api.constrains('quantity')
    def _check_quantity(self):
        for line in self:
            if line.quantity <= 0:
                raise ValidationError(_(
                    'La cantidad de «%s» tiene que ser mayor que cero.'
                ) % (line.name or ''))

    @api.onchange('product_id')
    def _onchange_product_id(self):
        """El nombre lo pone el catálogo, no quien carga la línea."""
        if self.product_id:
            self.name = self.product_id.display_name

    @api.depends('request_id.purchase_type')
    def _compute_product_domain(self):
        """El mismo catálogo que ofrece el portal, también acá.

        Si el desplegable del backend ofreciera cualquier producto, una
        línea cargada a mano podría apuntar a algo que el portal nunca
        habría dejado pedir, y el listado dejaría de significar lo mismo
        según por dónde entró.
        """
        insumos = json.dumps(
            self.env['purchase.internal.request']._insumo_product_domain()
        )

        comprables = json.dumps(PURCHASABLE_PRODUCT_DOMAIN)

        for line in self:
            line.product_domain = (
                insumos if line.request_id.purchase_type == 'insumo'
                else comprables
            )


class PurchaseInternalRequest(models.Model):
    """Lo que un empleado necesita que la empresa le compre.

    Nace en el portal interno —el empleado lista los productos con su
    link y sube fotos— y aterriza en Compras, que decide si se compra.
    No es una orden de compra ni pretende serlo: es el pedido previo, el
    que hoy llega por mail y se pierde entre los mails.

    El modelo no se llama `purchase.request` a propósito: ese nombre lo usa
    el módulo homónimo de la OCA y el repositorio ya trae otros módulos de
    purchase-workflow. Si algún día se instala, no se pisan.
    """

    _name = 'purchase.internal.request'
    _description = 'Solicitud de compra'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'request_date desc, id desc'

    name = fields.Char(
        string='Asunto',
        required=True,
        tracking=True,
        help='En una línea, de qué se trata el pedido.'
    )

    # A diferencia de las solicitudes de RRHH, acá el empleado no puede
    # quedar suelto como texto: Compras necesita saber a quién entregarle
    # lo que compra y a qué área imputarlo.
    employee_id = fields.Many2one(
        'hr.employee',
        string='Empleado',
        required=True,
        ondelete='restrict',
        tracking=True,
        index=True
    )

    # No se pregunta en el portal: sale de la ficha del empleado. Es
    # información gratis para Compras y un campo menos que completar.
    work_area_id = fields.Many2one(
        'hr.work.area',
        string='Área de trabajo',
        ondelete='set null',
        tracking=True
    )

    request_date = fields.Datetime(
        string='Fecha de la solicitud',
        default=fields.Datetime.now,
        tracking=True
    )

    # A dónde tiene que ir lo comprado. De acá sale la dirección del aviso:
    # no se escribe en ningún formulario porque son dos y no cambian.
    destination = fields.Selection(
        DESTINATIONS,
        string='Destino',
        default='lavalle',
        required=True,
        tracking=True
    )

    destination_address = fields.Char(
        string='Dirección del destino',
        compute='_compute_destination_address'
    )

    # La pone el solicitante: para cuándo lo necesita. No es una promesa de
    # Compras —esa es la fecha de llegada de cada ítem— sino el dato que
    # permite priorizar.
    expected_date = fields.Date(
        string='Fecha prevista',
        tracking=True,
        help='Para cuándo lo necesita quien lo pide.'
    )

    purchase_type = fields.Selection(
        PURCHASE_TYPES,
        string='Tipo de compra',
        default='no_productiva',
        required=True,
        tracking=True
    )

    line_ids = fields.One2many(
        'purchase.internal.request.line',
        'request_id',
        string='Productos',
        copy=True
    )

    line_count = fields.Integer(
        string='Ítems',
        compute='_compute_line_count'
    )

    # Sigue existiendo, pero ya no carga el pedido: es el «hola, buen día,
    # adjunto el detalle» y cualquier aclaración que no entre en un ítem.
    description = fields.Text(
        string='Comentario',
        tracking=True,
        help='Aclaraciones generales: para qué es, para cuándo se necesita, '
             'a quién preguntarle.'
    )

    # Las fotos son adjuntos y no un campo binario porque suelen ser
    # varias —la caja, la etiqueta, el repuesto roto— y con un solo
    # binario habría que elegir cuál se guarda.
    photo_ids = fields.Many2many(
        'ir.attachment',
        'purchase_internal_request_photo_rel',
        'request_id',
        'attachment_id',
        string='Fotos',
        help='Imágenes de lo que se necesita o del problema que motiva la '
             'compra.'
    )

    photo_count = fields.Integer(
        string='Cantidad de fotos',
        compute='_compute_photo_count'
    )

    # El widget many2many_binary lista nombres de archivo: para saber si la
    # foto es la que hacía falta hay que bajarla. Esto las muestra.
    #
    # sanitize=False porque el HTML lo arma este modelo y no lleva nada del
    # usuario más que el nombre del archivo, que va escapado: el saneador
    # le comería los estilos en línea y las miniaturas saldrían a tamaño
    # completo, una debajo de la otra.
    photo_gallery = fields.Html(
        string='Fotos',
        compute='_compute_photo_gallery',
        sanitize=False
    )

    state = fields.Selection([
        ('draft', 'Borrador'),
        ('pending', 'Pendiente de Aprobación'),
        ('approved', 'Aprobada'),
        ('rejected', 'Rechazada'),
    ], string='Estado', default='draft', required=True, tracking=True)

    approver_id = fields.Many2one(
        'res.users',
        string='Aprobador',
        readonly=True
    )

    approver_date = fields.Datetime(
        string='Fecha de aprobación',
        readonly=True
    )

    reject_id = fields.Many2one(
        'res.users',
        string='Rechazador',
        readonly=True
    )

    reject_date = fields.Datetime(
        string='Fecha de rechazo',
        readonly=True
    )

    resolution = fields.Text(
        string='Mensaje de Compras',
        tracking=True,
        help='Lo que Compras quiera decirle a quien pidió. Encabeza el '
             'aviso, arriba del detalle de los productos.'
    )

    active = fields.Boolean(
        string='Activo',
        default=True
    )

    # Cómo va a salir el aviso, con el mismo HTML que se manda. Compras
    # completa la entrega ítem por ítem y, sin esto, el resultado recién
    # se ve cuando ya se mandó: es decir, cuando ya no se puede corregir.
    #
    # sanitize=False porque el HTML lo arma este modelo y el texto del
    # usuario ya viene escapado: el saneador le comería los estilos en
    # línea, que son lo único que hace legible un correo.
    preview_html = fields.Html(
        string='Así va a salir el aviso',
        compute='_compute_preview_html',
        sanitize=False
    )

    @api.depends('photo_ids')
    def _compute_photo_count(self):
        for record in self:
            record.photo_count = len(record.photo_ids)

    @api.depends('photo_ids')
    def _compute_photo_gallery(self):
        for record in self:
            record.photo_gallery = record._gallery_html(record.photo_ids)

    def _gallery_html(self, adjuntos):
        """Las fotos como miniaturas, para mirarlas sin bajarlas.

        Se sirven por /web/image, que es la ruta que ya usa Odoo para las
        imágenes de los adjuntos: escala del lado del servidor, así una
        foto de celular no viaja entera solo para dibujar un cuadradito.
        """
        piezas = []

        for adjunto in adjuntos:
            piezas.append(
                '<a href="/web/image/%(id)s" target="_blank" '
                'title="%(nombre)s" '
                'style="display:inline-block;margin:0 10px 10px 0">'
                '<img src="/web/image/%(id)s/240x240" alt="%(nombre)s" '
                'style="width:150px;height:150px;object-fit:cover;'
                'border-radius:8px;border:1px solid #dee2e6"/></a>' % {
                    'id': adjunto.id,
                    'nombre': html_escape(adjunto.name or ''),
                }
            )

        if not piezas:
            return False

        return '<div>%s</div>' % ''.join(piezas)

    @api.depends('line_ids')
    def _compute_line_count(self):
        for record in self:
            record.line_count = len(record.line_ids)

    @api.depends('destination')
    def _compute_destination_address(self):
        for record in self:
            record.destination_address = DESTINATION_ADDRESSES.get(
                record.destination, ''
            )

    @api.depends(
        'resolution',
        'line_ids.quantity',
        'line_ids.name',
        'line_ids.url',
        'line_ids.delivery_date',
        'line_ids.delivery_note',
    )
    def _compute_preview_html(self):
        for record in self:
            record.preview_html = record._approval_body()

    @api.onchange('employee_id')
    def _onchange_employee_id(self):
        if self.employee_id and self.employee_id.work_area_id:
            self.work_area_id = self.employee_id.work_area_id

    # ------------------------------------------------------------------
    # Avisos
    # ------------------------------------------------------------------
    def _notification_partners(self):
        """A quién le llega la solicitud.

        A quien esté marcado como Responsable de solicitudes de compra. Si
        el grupo quedó vacío no se avisa a nadie, y eso se anota en el log:
        es preferible un aviso que no sale y se puede rastrear, a mandarlo
        a un grupo que nadie eligió y que después nadie mira.
        """
        self.ensure_one()

        group = self.env.ref(
            PURCHASE_REQUEST_MANAGER_GROUP, raise_if_not_found=False
        )

        partners = (
            group.sudo().user_ids.partner_id
            if group
            else self.env['res.partner'].browse()
        )

        if not partners:
            _logger.warning(
                'La solicitud de compra %s no le llegó a nadie: no hay '
                'ningún usuario marcado como Responsable de solicitudes '
                'de compra. Se asigna en Ajustes > Usuarios, en '
                '«Solicitudes de Compra».',
                self.id,
            )

        return partners

    # ------------------------------------------------------------------
    # Fotos
    # ------------------------------------------------------------------
    @api.model
    def _shrink_photo(self, datos, nombre=''):
        """Achica una foto para que el aviso se pueda mandar.

        Vive acá y no en el portal porque la usan dos: el alta, que achica
        al subir, y la migración, que achica lo que ya estaba guardado.

        Si el formato no se puede procesar, devuelve lo que le pasaron: es
        preferible una foto pesada a un pedido sin foto.
        """
        if not datos:
            return datos

        try:
            achicada = image_process(datos, size=PHOTO_MAX_SIZE)
        except Exception:
            _logger.warning(
                'No se pudo achicar la foto «%s» de una solicitud de '
                'compra; queda como estaba.', nombre
            )

            return datos

        return achicada or datos

    @api.model
    def _shrink_existing_photos(self):
        """Achica las fotos que se subieron antes de que el portal achicara.

        Va como <function> y no como script de migración para que corra
        también en las bases que ya están instaladas, sin depender de un
        cambio de versión del módulo. Corre una sola vez: la marca vive en
        ir.config_parameter; borrar ese parámetro la vuelve a habilitar.

        Se recorre de a un adjunto y se descarta el cache: leer `datas` de
        un recordset trae las fotos de a mil y se come la memoria del
        servidor justo durante el arranque.
        """
        parametros = self.env['ir.config_parameter'].sudo()
        clave = 'hr_enhancement.purchase_request_photos_shrunk'

        if parametros.get_param(clave):
            return

        Attachment = self.env['ir.attachment'].sudo()

        ids = Attachment.search([
            ('res_model', '=', 'purchase.internal.request'),
            ('mimetype', '=like', 'image/%'),
        ]).ids

        achicadas = 0

        for adjunto_id in ids:
            adjunto = Attachment.browse(adjunto_id)

            original = adjunto.datas
            nueva = self._shrink_photo(original, adjunto.name)

            if nueva and nueva != original:
                adjunto.write({'datas': nueva})
                achicadas += 1

            adjunto.invalidate_recordset(['datas'])

        if ids:
            _logger.info(
                'Solicitudes de compra: se revisaron %s fotos ya cargadas '
                'y se achicaron %s.', len(ids), achicadas
            )

        parametros.set_param(clave, '1')

    @api.model
    def _migrate_purchase_type_no_productiva(self):
        """«activa» se llamó «no productiva» desde siempre, pero tarde.

        Los pedidos cargados antes del cambio de nombre tienen guardado el
        código viejo, que ya no está en la lista: Odoo los mostraría con el
        tipo en blanco y el aviso saldría sin decir qué clase de compra es.

        Va por SQL a propósito. Es un renombre de un código interno, no un
        cambio de contenido: no tiene por qué ensuciar el historial de cada
        solicitud con una línea de seguimiento. Y es idempotente por
        naturaleza —después de la primera vez no queda ninguna fila con el
        valor viejo—, así que no necesita marca para no repetirse.
        """
        self.env.cr.execute(
            "UPDATE purchase_internal_request SET purchase_type = %s "
            "WHERE purchase_type = %s",
            ('no_productiva', 'activa'),
        )

        if self.env.cr.rowcount:
            _logger.info(
                'Solicitudes de compra: %s pedidos pasaron de «activa» a '
                '«no productiva».', self.env.cr.rowcount
            )

    # ------------------------------------------------------------------
    # Qué insumos se pueden pedir
    # ------------------------------------------------------------------
    @api.model
    def _insumo_category(self):
        """La categoría padre de insumos, si sigue existiendo.

        Se comprueba que exista en vez de confiar en el id guardado: un id
        que ya no está deja el buscador sin resultados y sin decir por qué,
        que es la peor forma de fallar.
        """
        valor = self.env['ir.config_parameter'].sudo().get_param(
            INSUMO_CATEGORY_PARAM, DEFAULT_INSUMO_CATEGORY_ID
        )

        try:
            categoria_id = int(valor or 0)
        except (TypeError, ValueError):
            categoria_id = 0

        if not categoria_id:
            return self.env['product.category'].browse()

        categoria = self.env['product.category'].sudo().browse(
            categoria_id
        ).exists()

        if not categoria:
            _logger.warning(
                'La categoría de insumos configurada (id %s) no existe. El '
                'buscador del portal va a ofrecer todo lo comprable hasta '
                'que se elija una en Ajustes.',
                categoria_id,
            )

        return categoria

    @api.model
    def _insumo_product_domain(self):
        """Qué productos se ofrecen en una compra de insumos.

        Lo comprable y, dentro de eso, lo que cuelgue de la categoría de
        insumos. `child_of` toma la categoría y todas sus hijas, así
        INSUMOS/LIMPIEZA entra sin tener que enumerar las subcategorías
        una por una ni volver acá cada vez que se crea otra.
        """
        dominio = list(PURCHASABLE_PRODUCT_DOMAIN)

        categoria = self._insumo_category()

        if categoria:
            dominio.append(('categ_id', 'child_of', categoria.id))

        return dominio

    @api.model
    def _seed_purchase_request_managers(self):
        """Deja al menos un Responsable la primera vez, y nada más.

        La visibilidad de los menús en Odoo es estrictamente por grupo, así
        que un grupo recién creado y vacío deja el menú invisible incluso
        para el administrador: no habría por dónde entrar a repartirlo.
        Esto le da el grupo al administrador y se corre a un costado.

        La marca en ir.config_parameter es lo que impide que vuelva a
        correr: si mañana el administrador se saca el grupo de encima,
        la próxima actualización no se lo devuelve.
        """
        parametros = self.env['ir.config_parameter'].sudo()
        clave = 'hr_enhancement.purchase_request_seed_done'

        if parametros.get_param(clave):
            return

        grupo = self.env.ref(
            PURCHASE_REQUEST_MANAGER_GROUP, raise_if_not_found=False
        )

        if not grupo:
            return

        if not grupo.user_ids:
            usuarios = self.env.ref(
                'base.user_admin', raise_if_not_found=False
            )

            # Bases donde el administrador de fábrica se archivó o se
            # renombró: se cae a quien tenga permisos de sistema, que es
            # quien igual podría darse el grupo solo.
            if not usuarios or not usuarios.active:
                sistema = self.env.ref(
                    'base.group_system', raise_if_not_found=False
                )

                usuarios = sistema.user_ids.filtered(
                    lambda user: (
                        user.active
                        and not user.share
                        and user.id != SUPERUSER_ID
                    )
                ) if sistema else self.env['res.users'].browse()

            if usuarios:
                grupo.sudo().write({
                    'user_ids': [(4, user.id) for user in usuarios],
                })

                _logger.info(
                    'Solicitudes de compra: se marcó como Responsable a %s. '
                    'Cambialo en Ajustes > Usuarios.',
                    ', '.join(usuarios.mapped('login')),
                )

        parametros.set_param(clave, '1')

    def _employee_partner(self):
        """A quién le contesta Compras.

        Primero el contacto del usuario de Odoo. Mucha gente del portal no
        tiene usuario, así que se cae al correo laboral de la ficha,
        reusando el contacto si ese correo ya está en la agenda: si no, se
        crea uno por cada respuesta.
        """
        self.ensure_one()

        user = self.employee_id.user_id

        if user and user.partner_id:
            return user.partner_id

        email = (self.employee_id.work_email or '').strip()

        if not email:
            return self.env['res.partner'].browse()

        Partner = self.env['res.partner'].sudo()

        partner = Partner.search([('email', '=ilike', email)], limit=1)

        if partner:
            return partner

        return Partner.create({
            'name': self.employee_id.name or email,
            'email': email,
            'comment': 'Creado desde el portal interno para avisar novedades '
                       'de solicitudes de compra.',
        })

    def _notify_employee(self, subject, body_html, adjuntos=None):
        """Le avisa a quien pidió, con las fotos que sume Compras.

        Las fotos llegan colgadas del asistente, que es un modelo
        transitorio: si se dejaran así, al pasar la limpieza automática
        quedarían apuntando a un registro que ya no existe, y el control
        de acceso de /web/image no tendría contra qué resolverlas.

        message_post solo repone las que vienen de mail.compose.message,
        así que se hace acá antes de postear. Además de arreglar eso, las
        deja en la caja de adjuntos de la solicitud.
        """
        self.ensure_one()

        # Antes de buscar destinatario: las fotos son de la solicitud aunque
        # el aviso no se pueda mandar por falta de correo.
        if adjuntos:
            adjuntos.sudo().write({
                'res_model': self._name,
                'res_id': self.id,
            })

        partner = self._employee_partner()

        if not partner:
            return

        self.message_post(
            subject=subject,
            body=body_html,
            partner_ids=partner.ids,
            attachment_ids=adjuntos.ids if adjuntos else None,
            subtype_xmlid='mail.mt_comment',
        )

    # ------------------------------------------------------------------
    # El detalle de los productos, escrito para leerlo en un correo
    # ------------------------------------------------------------------
    #
    # Se arma a mano y no con una plantilla QWeb porque el correo es esto y
    # nada más: la lista de ítems tal como la escribió quien pidió, con el
    # link debajo y, cuando Compras ya los completó, la fecha de llegada y
    # la dirección. Los estilos van en línea porque los clientes de correo
    # descartan las hojas de estilo.
    def _lines_html(self, con_entrega=False):
        """El detalle de los ítems en HTML.

        `con_entrega` suma el recuadro de envío debajo de cada ítem: solo
        tiene sentido cuando Compras ya cargó esos datos, es decir en el
        aviso de aprobación.
        """
        self.ensure_one()

        bloques = []

        for line in self.line_ids:
            partes = [
                '<p style="margin:18px 0 2px;font-size:14px">'
                '%(cantidad)s (cantidad) %(producto)s</p>' % {
                    'cantidad': line.quantity,
                    'producto': html_escape(line.name or ''),
                }
            ]

            url = (line.url or '').strip()

            if url:
                partes.append(
                    '<p style="margin:0 0 6px">'
                    '<a href="%(url)s" style="color:#1558d6">%(texto)s</a>'
                    '</p>' % {
                        'url': html_escape(url),
                        'texto': html_escape(url),
                    }
                )

            fecha = line.delivery_date
            detalle = (line.delivery_note or '').strip()

            if con_entrega and (fecha or detalle):
                filas = []

                if fecha:
                    filas.append(
                        '<div style="margin:0 0 6px"><b>Llega el %s</b></div>'
                        % fecha.strftime('%d/%m/%Y')
                    )

                if detalle:
                    filas.append(
                        '<div>%s</div>' % html_escape(detalle)
                    )

                partes.append(
                    '<div style="border:1px solid #e0e0e0;border-radius:8px;'
                    'background:#f8f9fa;padding:12px 14px;margin:0 0 6px;'
                    'font-size:13px;color:#3c4043">%s</div>'
                    % ''.join(filas)
                )

            bloques.append(''.join(partes))

        return ''.join(bloques)

    def _delivery_address(self):
        """A dónde va todo: la dirección del destino elegido."""
        self.ensure_one()

        return DESTINATION_ADDRESSES.get(self.destination, '')

    def _texto_html(self, texto):
        """Un campo de texto libre, listo para meter en el correo.

        El str() no sobra: html_escape devuelve un Markup, y Markup.replace
        escapa lo que le pasás, así que el <br/> saldría escrito en el
        correo en vez de cortar la línea.
        """
        escapado = str(html_escape((texto or '').strip()))

        return escapado.replace('\n', '<br/>')

    def _approval_body(self):
        """El cuerpo del aviso de aprobación.

        Vive aparte porque lo usan dos: el correo que se manda al aprobar
        y la vista previa del formulario. Si se separaran, la previa
        mentiría en cuanto alguien tocara uno de los dos.
        """
        self.ensure_one()

        direccion = self._delivery_address()

        # Markup: los valores ya van escapados con html_escape. Sin esto Odoo
        # 19 escaparía el HTML entero y el aviso mostraría las etiquetas.
        cuerpo = (
            '<p>%(saludo)s</p>'
            '%(items)s'
            '%(entrega)s'
            '<p style="margin-top:22px">Saludos.</p>'
        ) % {
            'saludo': self._texto_html(self.resolution) or (
                'Hola, buen día. Adjunto el detalle de los elementos '
                'requeridos.'
            ),
            'items': self._lines_html(con_entrega=True),
            # Una sola vez y al pie: repetir la misma dirección debajo de
            # cada ítem es ruido, y por destino nunca cambia.
            'entrega': (
                '<p style="margin-top:20px;font-size:13px;color:#3c4043">'
                'Se retira en <b>%(direccion)s</b> (%(destino)s).</p>' % {
                    'direccion': html_escape(direccion),
                    'destino': html_escape(
                        dict(DESTINATIONS).get(self.destination, '')
                    ),
                }
            ) if direccion else '',
        }

        return Markup(cuerpo)

    # ------------------------------------------------------------------
    # Circuito
    # ------------------------------------------------------------------
    def action_confirm(self):
        for record in self:
            if record.state != 'draft':
                raise UserError(_(
                    'Solo se puede enviar una solicitud en borrador.'
                ))

            if not record.line_ids:
                raise UserError(_(
                    'Cargá al menos un producto antes de enviar la '
                    'solicitud.'
                ))

            record.state = 'pending'

            partners = record._notification_partners()

            if not partners:
                continue

            record.message_post(
                subject=NOTIFICATION_SUBJECT,
                # Markup: todo lo interpolado ya pasa por html_escape.
                body=Markup((
                    '<p><b>%(quien)s</b> (%(area)s) pide que se le compre '
                    '&mdash; %(tipo)s:</p>'
                    '%(items)s'
                    '%(comentario)s'
                    '<p style="margin-top:18px;font-size:13px;color:#3c4043">'
                    '<b>Destino:</b> %(destino)s (%(direccion)s)<br/>'
                    '<b>Fecha prevista:</b> %(prevista)s</p>'
                    '<p style="margin-top:10px;color:#5f6368;font-size:13px">'
                    'Fotos adjuntas: %(fotos)s</p>'
                ) % {
                    'quien': html_escape(record.employee_id.name or ''),
                    'area': html_escape(
                        record.work_area_id.name or _('sin área')
                    ),
                    'tipo': html_escape(
                        dict(PURCHASE_TYPES).get(record.purchase_type, '')
                    ),
                    'items': record._lines_html(),
                    'comentario': (
                        '<p style="margin-top:16px">%s</p>'
                        % record._texto_html(record.description)
                    ) if record.description else '',
                    'destino': html_escape(
                        dict(DESTINATIONS).get(record.destination, '')
                    ),
                    'direccion': html_escape(record._delivery_address()),
                    'prevista': (
                        record.expected_date.strftime('%d/%m/%Y')
                        if record.expected_date
                        else _('sin fecha')
                    ),
                    'fotos': record.photo_count or _('ninguna'),
                }),
                partner_ids=partners.ids,
                # Las fotos van adjuntas, no solo contadas: son la mitad
                # del pedido, y hasta acá el aviso decía «Fotos adjuntas: 2»
                # sin traer ninguna.
                attachment_ids=record.photo_ids.ids or None,
                subtype_xmlid='mail.mt_comment',
            )

    # ------------------------------------------------------------------
    # Resolver: aprobar o rechazar
    # ------------------------------------------------------------------
    #
    # Los dos pasan por un asistente y no por un botón directo, porque los
    # dos necesitan algo que el formulario no tiene a mano: al aprobar, las
    # fotos de lo que se compró; al rechazar, la explicación. Pedirlo en el
    # momento de resolver es lo que garantiza que el aviso salga con eso.
    def action_approve(self):
        return self._open_resolve_wizard('approve')

    def action_reject(self):
        return self._open_resolve_wizard('reject')

    def _open_resolve_wizard(self, modo):
        self.ensure_one()

        if self.state != 'pending':
            raise UserError(_(
                'Solo se puede resolver una solicitud pendiente.'
            ))

        return {
            'type': 'ir.actions.act_window',
            'name': (
                _('Aprobar y avisar') if modo == 'approve'
                else _('Rechazar la solicitud')
            ),
            'res_model': 'purchase.internal.request.resolve',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_request_id': self.id,
                'default_mode': modo,
            },
        }

    def _resolve_approve(self, mensaje, adjuntos):
        """Aprueba y le manda a quien pidió el detalle con las fotos."""
        self.ensure_one()

        if self.state != 'pending':
            raise UserError(_(
                'Solo se puede aprobar una solicitud pendiente.'
            ))

        self.write({
            'state': 'approved',
            'approver_id': self.env.user.id,
            'approver_date': fields.Datetime.now(),
            # Se guarda antes de armar el cuerpo: el mensaje lo encabeza.
            'resolution': mensaje or self.resolution,
        })

        self._notify_employee(
            NOTIFICATION_SUBJECT,
            self._approval_body(),
            adjuntos,
        )

    def _resolve_reject(self, mensaje, adjuntos):
        """Rechaza y le explica a quien pidió por qué."""
        self.ensure_one()

        if self.state != 'pending':
            raise UserError(_(
                'Solo se puede rechazar una solicitud pendiente.'
            ))

        self.write({
            'state': 'rejected',
            'reject_id': self.env.user.id,
            'reject_date': fields.Datetime.now(),
            'resolution': mensaje,
        })

        self._notify_employee(
            NOTIFICATION_SUBJECT,
            Markup((
                '<p>Tu solicitud de compra <b>%(asunto)s</b> fue '
                '<b>rechazada</b>.</p><p>%(respuesta)s</p>'
                '%(items)s'
            ) % {
                'asunto': html_escape(self.name or ''),
                'respuesta': self._texto_html(mensaje),
                'items': self._lines_html(),
            }),
            adjuntos,
        )

    def action_reset_draft(self):
        for record in self:
            if record.state not in ('rejected', 'pending'):
                raise UserError(_(
                    'Solo se pueden volver a borrador las solicitudes '
                    'pendientes o rechazadas.'
                ))

        self.write({
            'state': 'draft',
            'approver_id': False,
            'approver_date': False,
            'reject_id': False,
            'reject_date': False,
        })
