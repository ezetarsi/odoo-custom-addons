# -*- coding: utf-8 -*-

import logging

from odoo import _, api, fields, models, SUPERUSER_ID
from odoo.exceptions import UserError, ValidationError
from odoo.tools import html_escape

_logger = logging.getLogger(__name__)

# Quién se hace cargo de las solicitudes de compra.
#
# Grupo propio y no el de la app de Compras: administrar órdenes de compra
# y hacerse cargo de estos pedidos son dos cosas distintas, y casi nunca
# las hace la misma gente. Tampoco tiene nada que ver con RR.HH.: el
# pedido lo hace un empleado, pero lo resuelve Compras.
PURCHASE_REQUEST_MANAGER_GROUP = 'hr_enhancement.group_purchase_request_manager'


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

    name = fields.Char(
        string='Producto',
        required=True,
        help='Qué es, en las palabras del que lo pide. '
             'Ej. «placa de puertos SATA».'
    )

    url = fields.Char(
        string='Link',
        help='Dónde lo vio: Mercado Libre, la web del proveedor, lo que sea.'
    )

    # ------------------------------------------------------------------
    # Lo que completa Compras al resolver.
    #
    # Son los dos datos que hoy se copian a mano del mail de la tienda:
    # cuándo llega y a dónde. Van por ítem porque cada envío tiene su
    # fecha, que es justamente lo que el que pidió quiere saber.
    # ------------------------------------------------------------------
    delivery_info = fields.Char(
        string='Entrega',
        help='Cuándo llega. Ej. «Llega mañana a tu domicilio» o «Llega '
             'entre el lunes y el jueves 11/jun».'
    )

    delivery_address = fields.Char(
        string='Dirección de entrega',
        help='A dónde llega. Ej. «Lavalle 2540, Capital Federal».'
    )

    @api.constrains('quantity')
    def _check_quantity(self):
        for line in self:
            if line.quantity <= 0:
                raise ValidationError(_(
                    'La cantidad de «%s» tiene que ser mayor que cero.'
                ) % (line.name or ''))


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

    @api.depends('line_ids')
    def _compute_line_count(self):
        for record in self:
            record.line_count = len(record.line_ids)

    @api.depends(
        'resolution',
        'line_ids.quantity',
        'line_ids.name',
        'line_ids.url',
        'line_ids.delivery_info',
        'line_ids.delivery_address',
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
            group.sudo().users.mapped('partner_id')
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

        if not grupo.users:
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

                usuarios = sistema.users.filtered(
                    lambda user: (
                        user.active
                        and not user.share
                        and user.id != SUPERUSER_ID
                    )
                ) if sistema else self.env['res.users'].browse()

            if usuarios:
                grupo.sudo().write({
                    'users': [(4, user.id) for user in usuarios],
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

    def _notify_employee(self, subject, body_html):
        self.ensure_one()

        partner = self._employee_partner()

        if not partner:
            return

        self.message_post(
            subject=subject,
            body=body_html,
            partner_ids=partner.ids,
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

            entrega = (line.delivery_info or '').strip()
            direccion = (line.delivery_address or '').strip()

            if con_entrega and (entrega or direccion):
                filas = []

                if entrega:
                    filas.append(
                        '<div style="margin:0 0 6px">'
                        '<b>Envío:</b> %s</div>' % html_escape(entrega)
                    )

                if direccion:
                    filas.append(
                        '<div><b>Dirección:</b> %s</div>'
                        % html_escape(direccion)
                    )

                partes.append(
                    '<div style="border:1px solid #e0e0e0;border-radius:8px;'
                    'background:#f8f9fa;padding:12px 14px;margin:0 0 6px;'
                    'font-size:13px;color:#3c4043">%s</div>'
                    % ''.join(filas)
                )

            bloques.append(''.join(partes))

        return ''.join(bloques)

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

        return (
            '<p>%(saludo)s</p>'
            '%(items)s'
            '<p style="margin-top:22px">Saludos.</p>'
        ) % {
            'saludo': self._texto_html(self.resolution) or (
                'Hola, buen día. Adjunto el detalle de los elementos '
                'requeridos.'
            ),
            'items': self._lines_html(con_entrega=True),
        }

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
                subject=_('Nueva solicitud de compra: %s') % record.name,
                body=(
                    '<p><b>%(quien)s</b> (%(area)s) pide que se le compre:</p>'
                    '%(items)s'
                    '%(comentario)s'
                    '<p style="margin-top:16px;color:#5f6368;font-size:13px">'
                    'Fotos adjuntas: %(fotos)s</p>'
                ) % {
                    'quien': html_escape(record.employee_id.name or ''),
                    'area': html_escape(
                        record.work_area_id.name or _('sin área')
                    ),
                    'items': record._lines_html(),
                    'comentario': (
                        '<p style="margin-top:16px">%s</p>'
                        % record._texto_html(record.description)
                    ) if record.description else '',
                    'fotos': record.photo_count or _('ninguna'),
                },
                partner_ids=partners.ids,
                subtype_xmlid='mail.mt_comment',
            )

    def action_approve(self):
        for record in self:
            if record.state != 'pending':
                raise UserError(_(
                    'Solo se puede aprobar una solicitud pendiente.'
                ))

            record.write({
                'state': 'approved',
                'approver_id': self.env.user.id,
                'approver_date': fields.Datetime.now(),
            })

            record._notify_employee(
                _('Compras: %s') % record.name,
                record._approval_body(),
            )

    def action_reject(self):
        for record in self:
            if record.state != 'pending':
                raise UserError(_(
                    'Solo se puede rechazar una solicitud pendiente.'
                ))

            record.write({
                'state': 'rejected',
                'reject_id': self.env.user.id,
                'reject_date': fields.Datetime.now(),
            })

            record._notify_employee(
                _('Solicitud de compra rechazada: %s') % record.name,
                (
                    '<p>Tu solicitud de compra <b>%(asunto)s</b> fue '
                    '<b>rechazada</b>.</p><p>%(respuesta)s</p>'
                    '%(items)s'
                ) % {
                    'asunto': html_escape(record.name or ''),
                    'respuesta': record._texto_html(record.resolution) or (
                        'Consultá con Compras por los motivos.'
                    ),
                    'items': record._lines_html(),
                },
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
