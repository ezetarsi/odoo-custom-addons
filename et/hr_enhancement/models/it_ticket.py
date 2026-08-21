# -*- coding: utf-8 -*-
"""Correo de aviso de los tickets abiertos desde el portal interno.

El portal lo usa gente que muchas veces no tiene usuario de Odoo, así que
el ticket no tiene a quién notificarle: `requester_user_id` queda vacío y
los seguidores del ticket no incluyen al solicitante. Este campo guarda un
correo de contacto y lo suma como seguidor, que es la forma nativa de que
le lleguen todas las novedades sin escribir código de envío aparte.
"""

from odoo import models, fields, api


class ItTicket(models.Model):
    _inherit = 'it.ticket'

    requester_email = fields.Char(
        string='Correo de aviso',
        help='Correo indicado en el portal para recibir las novedades del '
             'ticket. Se agrega como seguidor, así que le llegan los mismos '
             'avisos que a cualquier seguidor.',
        tracking=True,
    )

    @api.model
    def _find_or_create_notify_partner(self, email, name=None):
        """Contacto al que mandarle los avisos del ticket.

        Se reutiliza el contacto si el correo ya existe, para no llenar la
        agenda con un contacto nuevo por cada ticket.
        """
        email = (email or '').strip()

        if not email:
            return self.env['res.partner']

        Partner = self.env['res.partner'].sudo()

        partner = Partner.search([('email', '=ilike', email)], limit=1)

        if partner:
            return partner

        return Partner.create({
            'name': name or email,
            'email': email,
            'comment': 'Creado desde el portal interno para avisar novedades '
                       'de tickets de IT.',
        })

    def subscribe_notify_email(self, email, name=None):
        """Suma el correo de aviso como seguidor del ticket."""
        self.ensure_one()

        partner = self._find_or_create_notify_partner(email, name)

        if not partner:
            return False

        self.sudo().message_subscribe(partner_ids=partner.ids)

        return partner
