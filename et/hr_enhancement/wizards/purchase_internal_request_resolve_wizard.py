# -*- coding: utf-8 -*-
"""Resolver una solicitud de compra: aprobarla o rechazarla.

Los dos caminos pasan por acá y no por un botón directo porque los dos
necesitan algo que el formulario de la solicitud no tiene: al aprobar, las
fotos de lo que se compró, para que el que pidió vea qué le llega; al
rechazar, la explicación de por qué. Pedirlo en el momento de resolver es
lo que garantiza que el aviso salga con eso adentro y no con un «consultá
con Compras».
"""

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class PurchaseInternalRequestResolve(models.TransientModel):
    _name = 'purchase.internal.request.resolve'
    _description = 'Resolver una solicitud de compra'

    request_id = fields.Many2one(
        'purchase.internal.request',
        string='Solicitud',
        required=True,
        ondelete='cascade'
    )

    mode = fields.Selection([
        ('approve', 'Aprobar'),
        ('reject', 'Rechazar'),
    ], string='Qué se hace', required=True)

    request_name = fields.Char(
        related='request_id.name',
        string='Asunto',
        readonly=True
    )

    employee_id = fields.Many2one(
        related='request_id.employee_id',
        string='Le llega a',
        readonly=True
    )

    # De esto depende que la foto sea obligatoria o no: en una compra no
    # productiva el producto lo describió alguien con palabras y la foto es
    # la única forma de que vea qué le llega; en una de insumos el catálogo
    # ya dice exactamente cuál es.
    purchase_type = fields.Selection(
        related='request_id.purchase_type',
        readonly=True
    )

    message = fields.Text(
        string='Mensaje',
        help='Lo que se le escribe a quien pidió. Al aprobar encabeza el '
             'detalle de los productos; al rechazar es la explicación.'
    )

    photo_ids = fields.Many2many(
        'ir.attachment',
        'purchase_internal_request_resolve_photo_rel',
        'wizard_id',
        'attachment_id',
        string='Fotos'
    )

    @api.model
    def default_get(self, fields_list):
        """Arranca con el mensaje que ya tenga cargado la solicitud.

        Compras suele escribirlo mientras carga las fechas de llegada, y
        perderlo al abrir el asistente sería hacerlo escribir dos veces.
        """
        valores = super().default_get(fields_list)

        solicitud = self.env['purchase.internal.request'].browse(
            valores.get('request_id')
        ).exists()

        if solicitud and not valores.get('message'):
            valores['message'] = solicitud.resolution

        return valores

    def action_confirm(self):
        self.ensure_one()

        mensaje = (self.message or '').strip()

        if self.mode == 'approve':
            # En una compra no productiva la foto es el punto del aviso: el
            # producto lo describió alguien con palabras y es la única
            # forma de que vea qué le llega. En una de insumos no hace
            # falta: el catálogo ya dice exactamente cuál es.
            if not self.photo_ids and self.purchase_type != 'insumo':
                raise UserError(_(
                    'Subí al menos una foto de lo que se compró: es lo que '
                    'le va a llegar a quien hizo el pedido.'
                ))

            self.request_id._resolve_approve(mensaje, self.photo_ids)
        else:
            if not mensaje:
                raise UserError(_(
                    'Explicá por qué se rechaza: el aviso sale con este '
                    'texto y es lo único que va a leer quien pidió.'
                ))

            self.request_id._resolve_reject(mensaje, self.photo_ids)

        return {'type': 'ir.actions.act_window_close'}
