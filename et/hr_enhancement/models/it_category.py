# -*- coding: utf-8 -*-

from odoo import fields, models

# Debe coincidir con IT_REQUEST_TYPES del controlador del portal.
PORTAL_REQUEST_TYPES = [
    ('malfunction', 'Algo no funciona'),
    ('equipment', 'Necesito un equipo o accesorio'),
    ('software', 'Necesito software, licencia o acceso'),
    ('return', 'Devolver o dar de baja un equipo'),
    ('onboarding', 'Alta de un empleado nuevo'),
    ('offboarding', 'Baja de un empleado'),
    ('other', 'Otra cosa'),
]


class ItCategory(models.Model):
    """Puente entre el portal interno y las categorías de IT.

    El portal le pregunta al empleado en castellano llano qué necesita. Este
    campo traduce esa respuesta a una categoría real, que a su vez rutea el
    ticket al grupo de soporte que corresponde. Sin esto el ticket llega sin
    clasificar y alguien tiene que hacerlo a mano.
    """

    _inherit = 'it.category'

    portal_request_type = fields.Selection(
        PORTAL_REQUEST_TYPES,
        string='Opción del portal interno',
        help='Cuando alguien elige esta opción en el portal, el ticket se '
             'crea con esta categoría. Si hay varias categorías con la misma '
             'opción se usa la primera; si no hay ninguna, el ticket queda '
             'sin categoría y lo clasifica IT.'
    )


class ItCatalog(models.Model):
    """Qué licencias y accesos se pueden pedir desde el portal interno.

    El equipamiento físico no sale de acá: el empleado pide «un mouse», no
    «Logitech M170», así que el portal le ofrece una lista fija de tipos de
    cosa y el modelo concreto lo decide IT al entregar.

    Con el software es distinto —quien necesita AutoCAD sabe que necesita
    AutoCAD— y por eso esas sí se eligen del catálogo.
    """

    _inherit = 'it.catalog'

    available_in_portal = fields.Boolean(
        string='Se puede pedir desde el portal',
        help='Solo aplica a licencias, accesos y servicios: son los que el '
             'empleado elige por su nombre en el portal interno. Si no marcás '
             'ninguno se muestran todos.'
    )
