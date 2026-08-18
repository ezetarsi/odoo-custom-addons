# -*- coding: utf-8 -*-

from odoo import fields, models

# Debe coincidir con IT_REQUEST_TYPES del controlador del portal.
PORTAL_REQUEST_TYPES = [
    ('malfunction', 'Algo no funciona'),
    ('equipment', 'Necesito un equipo o accesorio'),
    ('software', 'Necesito software, licencia o acceso'),
    ('return', 'Devolver o dar de baja un equipo'),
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
    """Qué puede pedir un empleado desde el portal interno.

    El empleado pide «un mouse», no «Logitech M170»: el modelo concreto lo
    elige IT. Por eso lo que se ofrece en el portal es una lista corta y
    genérica que arma el responsable, no el catálogo entero.
    """

    _inherit = 'it.catalog'

    available_in_portal = fields.Boolean(
        string='Se puede pedir desde el portal',
        help='Aparece en el formulario del portal interno. Conviene marcar '
             'entradas genéricas —«Notebook», «Mouse», «Auriculares»— y no '
             'los modelos concretos, que los decide IT al momento de '
             'entregar.'
    )
