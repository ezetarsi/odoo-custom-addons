# -*- coding: utf-8 -*-
"""Preparación del esquema antes de que Odoo actualice el módulo.

Corre antes de que se toquen las tablas, así que es el único momento en el que
se puede renombrar una columna sin perder los datos: si dejamos que Odoo cree
`model_name` por su cuenta, `model` queda huérfana y el contenido se pierde.
"""

import logging

_logger = logging.getLogger(__name__)


def _column_exists(cr, table, column):
    cr.execute(
        """
        SELECT 1 FROM information_schema.columns
         WHERE table_name = %s AND column_name = %s
        """,
        (table, column),
    )
    return bool(cr.fetchone())


def _table_exists(cr, table):
    cr.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = %s", (table,)
    )
    return bool(cr.fetchone())


def migrate(cr, version):
    if not version:
        return

    _rename_catalog_model_column(cr)
    _fix_sequence_codes(cr)
    _drop_assigned_asset_state(cr)
    _backup_computed_fields(cr)
    _warn_about_duplicate_assignments(cr)


def _rename_catalog_model_column(cr):
    """it.catalog.model -> model_name.

    `model` sobre un models.Model se lee raro y confunde a quien lea el código
    después.
    """
    if not _table_exists(cr, 'it_catalog'):
        return

    if _column_exists(cr, 'it_catalog', 'model') and \
            not _column_exists(cr, 'it_catalog', 'model_name'):
        cr.execute('ALTER TABLE it_catalog RENAME COLUMN "model" TO model_name')
        _logger.info('it_catalog: columna "model" renombrada a "model_name".')


def _fix_sequence_codes(cr):
    """Corrige los códigos que nunca coincidieron con lo que pide el código.

    Los registros son noupdate=1 para que se puedan personalizar los prefijos,
    así que la carga de datos no los va a tocar: hay que arreglarlos acá.
    """
    fixes = [
        ('it.inside.enhancement.it.ticket', 'it.ticket'),
        ('it.inside.enhancement.it.assignment', 'it.assignment'),
    ]

    for old_code, new_code in fixes:
        cr.execute(
            "UPDATE ir_sequence SET code = %s WHERE code = %s", (new_code, old_code)
        )
        if cr.rowcount:
            _logger.info(
                'ir_sequence: código %s corregido a %s.', old_code, new_code
            )


def _drop_assigned_asset_state(cr):
    """«Asignado» deja de ser un estado del equipo.

    Pasa a derivarse de la existencia de una asignación viva, así que las
    unidades que estaban en 'assigned' vuelven a 'available': su tenencia la
    va a reponer el compute a partir de it_assignment.
    """
    if not _table_exists(cr, 'it_asset'):
        return

    cr.execute(
        "UPDATE it_asset SET state = 'available' WHERE state = 'assigned'"
    )
    if cr.rowcount:
        _logger.info(
            'it_asset: %s unidades pasadas de «assigned» a «available»; la '
            'tenencia se recalcula desde las asignaciones.',
            cr.rowcount,
        )


def _backup_computed_fields(cr):
    """Guarda los valores que ahora pasan a ser compute almacenado.

    it_ticket.priority y it_catalog.requires_asset dejan de ser campos sueltos
    y pasan a calcularse. Si no guardamos lo que había, la primera recomputada
    del upgrade pisa todas las prioridades cargadas a mano con «Baja».
    """
    if _table_exists(cr, 'it_ticket'):
        cr.execute('DROP TABLE IF EXISTS it_ticket_migration_backup')
        cr.execute(
            """
            CREATE TABLE it_ticket_migration_backup AS
                 SELECT id, priority FROM it_ticket
            """
        )
        _logger.info('it_ticket: prioridades respaldadas antes de recalcular.')

    if _table_exists(cr, 'it_catalog'):
        cr.execute('DROP TABLE IF EXISTS it_catalog_migration_backup')
        cr.execute(
            """
            CREATE TABLE it_catalog_migration_backup AS
                 SELECT id, requires_asset FROM it_catalog
            """
        )
        _logger.info('it_catalog: requires_asset respaldado antes de recalcular.')


def _warn_about_duplicate_assignments(cr):
    """Avisa si hay unidades con más de una asignación viva.

    No se tocan los datos a propósito: decidir cuál de las dos vale es una
    decisión de negocio. Mientras existan, el índice único no se puede crear.
    """
    if not _table_exists(cr, 'it_assignment'):
        return

    cr.execute(
        """
        SELECT asset_id, count(*)
          FROM it_assignment
         WHERE asset_id IS NOT NULL AND state = 'active'
      GROUP BY asset_id
        HAVING count(*) > 1
        """
    )
    duplicates = cr.fetchall()

    if duplicates:
        _logger.error(
            'Hay %s unidades con más de una asignación activa (ids de activo: '
            '%s). Resolvelas a mano y volvé a actualizar el módulo: hasta '
            'entonces no se puede crear el índice único que impide la doble '
            'asignación.',
            len(duplicates),
            ', '.join(str(asset_id) for asset_id, _count in duplicates),
        )
