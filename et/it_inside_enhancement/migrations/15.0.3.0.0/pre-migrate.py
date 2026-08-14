# -*- coding: utf-8 -*-
"""Pasa la numeración de asignaciones a mensual.

El registro de la secuencia es noupdate=1 para que se puedan personalizar los
prefijos, así que la carga de datos no lo va a tocar: hay que actualizarlo acá.
"""

import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return

    cr.execute(
        """
        UPDATE ir_sequence
           SET prefix = 'ASG/%%(range_year)s/%%(range_month)s/',
               use_date_range = true
         WHERE code = 'it.assignment'
        """
    )

    if cr.rowcount:
        _logger.info(
            'ir_sequence: la numeración de asignaciones pasa a ASG/AAAA/MM/ '
            'con reinicio mensual.'
        )

    # Las referencias ya emitidas no se tocan: renumerar documentos que
    # pueden estar impresos en un acta firmada sería peor que la mezcla.
