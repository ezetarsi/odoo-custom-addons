# -*- coding: utf-8 -*-
"""Resolución robusta de las secuencias del módulo.

`next_by_code` devuelve False en silencio en tres situaciones distintas, y en
las tres el registro termina llamándose «Nuevo» sin que nadie se entere:

1. La secuencia quedó con un código viejo. Pasaba con los códigos originales
   (`it.inside.enhancement.it.ticket`); el registro es noupdate=1, así que la
   carga de datos no lo corrige nunca.
2. La secuencia está atada a otra compañía. `next_by_code` filtra por
   `company_id` y no avisa cuando no encuentra nada.
3. El registro de datos no existe.

Buscar por XML id —que no cambia— y reponer el código cubre los tres casos.
"""

import logging

_logger = logging.getLogger(__name__)


def resolve_sequence(env, xmlid, code):
    """Devuelve la secuencia del módulo, reparando su código si drifteó."""
    sequence = env.ref(xmlid, raise_if_not_found=False)

    if sequence:
        sequence = sequence.sudo()

        if sequence.code != code:
            _logger.warning(
                'ir.sequence %s tenía el código «%s»; se corrige a «%s».',
                xmlid, sequence.code, code,
            )
            sequence.code = code

        return sequence

    # Búsqueda directa, sin el filtro por compañía que aplica next_by_code.
    return env['ir.sequence'].sudo().search([('code', '=', code)], limit=1)


def next_reference(env, xmlid, code):
    """Próximo número de la secuencia, o False si no hay forma de obtenerlo."""
    sequence = resolve_sequence(env, xmlid, code)

    if not sequence:
        _logger.error(
            'No se encontró la secuencia «%s» (%s): el registro va a quedar '
            'sin numerar. Revisá Ajustes → Técnico → Secuencias.',
            code, xmlid,
        )
        return False

    return sequence.next_by_id()
