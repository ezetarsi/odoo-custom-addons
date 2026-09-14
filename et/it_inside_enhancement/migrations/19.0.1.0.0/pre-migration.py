# -*- coding: utf-8 -*-
"""Migración 15.0 -> 19.0 de it_inside_enhancement (antes de cargar datos).

Qué resuelve
------------
En 19 los grupos cuelgan de ``res.groups.privilege`` y no de
``ir.module.category``. Si la base pasó por la migración estándar de ``base``,
es probable que esta ya haya creado un privilegio para la categoría «Mesa de
ayuda IT» y colgado ahí a ``group_it_agent`` y ``group_it_manager``.

El XML del módulo trae su propio privilegio (``res_groups_privilege_it``). Sin
este script se crearía un segundo privilegio con el mismo nombre, los grupos
se moverían al nuevo y el viejo quedaría vacío en la ficha del usuario.

Lo que hace es adoptar el privilegio existente con el xmlid del módulo, para
que la carga del XML lo actualice en lugar de duplicarlo. No borra nada.

Idempotente: no hace nada si es una instalación nueva, si la columna
``privilege_id`` no existe, si el xmlid ya existe, si los grupos no tienen
privilegio o si ese privilegio lo comparte algún grupo ajeno al módulo.
"""

import logging

_logger = logging.getLogger(__name__)

MODULE = 'it_inside_enhancement'
PRIVILEGE_XMLID = 'res_groups_privilege_it'
GROUP_XMLIDS = ('group_it_agent', 'group_it_manager')


def _column_exists(cr, table, column):
    cr.execute(
        """
        SELECT 1
          FROM information_schema.columns
         WHERE table_name = %s
           AND column_name = %s
        """,
        (table, column),
    )
    return bool(cr.fetchone())


def _adopt_existing_privilege(cr):
    if not _column_exists(cr, 'res_groups', 'privilege_id'):
        return

    cr.execute(
        "SELECT 1 FROM ir_model_data WHERE module = %s AND name = %s",
        (MODULE, PRIVILEGE_XMLID),
    )
    if cr.fetchone():
        return

    cr.execute(
        """
        SELECT DISTINCT g.privilege_id
          FROM res_groups g
          JOIN ir_model_data d
            ON d.model = 'res.groups'
           AND d.res_id = g.id
           AND d.module = %s
           AND d.name IN %s
         WHERE g.privilege_id IS NOT NULL
        """,
        (MODULE, GROUP_XMLIDS),
    )
    privilege_ids = [row[0] for row in cr.fetchall()]

    if not privilege_ids:
        # La carga del XML crea el privilegio desde cero.
        return

    if len(privilege_ids) > 1:
        _logger.warning(
            '%s: los grupos de IT cuelgan de privilegios distintos (%s). No se '
            'adopta ninguno: el XML crea «%s» y los que queden vacíos se '
            'revisan a mano.', MODULE, privilege_ids, PRIVILEGE_XMLID,
        )
        return

    privilege_id = privilege_ids[0]

    # Solo se adopta si es exclusivo de los grupos del módulo: si lo comparte
    # un grupo de otra aplicación, renombrarlo desde el XML la afectaría.
    cr.execute(
        """
        SELECT 1
          FROM res_groups g
         WHERE g.privilege_id = %s
           AND NOT EXISTS (
                   SELECT 1
                     FROM ir_model_data d
                    WHERE d.model = 'res.groups'
                      AND d.res_id = g.id
                      AND d.module = %s
                      AND d.name IN %s
               )
         LIMIT 1
        """,
        (privilege_id, MODULE, GROUP_XMLIDS),
    )
    if cr.fetchone():
        _logger.warning(
            '%s: el privilegio %s de los grupos de IT también lo usan grupos '
            'de otros módulos. No se adopta: el XML crea «%s».',
            MODULE, privilege_id, PRIVILEGE_XMLID,
        )
        return

    cr.execute(
        """
        INSERT INTO ir_model_data (module, name, model, res_id, noupdate)
        VALUES (%s, %s, 'res.groups.privilege', %s, false)
        """,
        (MODULE, PRIVILEGE_XMLID, privilege_id),
    )
    _logger.info(
        '%s: el privilegio %s existente se adoptó como %s.%s.',
        MODULE, privilege_id, MODULE, PRIVILEGE_XMLID,
    )


def migrate(cr, version):
    if not version:
        return

    _adopt_existing_privilege(cr)
