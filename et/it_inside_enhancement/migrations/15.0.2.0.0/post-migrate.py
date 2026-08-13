# -*- coding: utf-8 -*-
"""Reposición de datos una vez que el esquema nuevo ya está en su lugar."""

import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

# Prioridad vieja -> (impacto, urgencia) que la matriz vuelve a producir.
PRIORITY_TO_IMPACT_URGENCY = {
    '3': ('high', 'high'),
    '2': ('high', 'medium'),
    '1': ('medium', 'medium'),
    '0': ('low', 'low'),
}


def _table_exists(cr, table):
    cr.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = %s", (table,)
    )
    return bool(cr.fetchone())


def migrate(cr, version):
    if not version:
        return

    env = api.Environment(cr, SUPERUSER_ID, {})

    _restore_priorities(cr, env)
    _restore_requires_asset(cr, env)
    _relink_ticket_lines(cr)
    _renumber_placeholder_names(env)
    _recompute_derived_fields(env)


def _restore_priorities(cr, env):
    """Reconstruye impacto y urgencia desde la prioridad que había.

    Así la matriz vuelve a producir exactamente la prioridad original y nadie
    se encuentra con que todos sus tickets urgentes pasaron a «Baja».
    """
    if not _table_exists(cr, 'it_ticket_migration_backup'):
        return

    cr.execute('SELECT id, priority FROM it_ticket_migration_backup')
    rows = cr.fetchall()

    for ticket_id, priority in rows:
        impact, urgency = PRIORITY_TO_IMPACT_URGENCY.get(
            priority, ('medium', 'medium')
        )
        cr.execute(
            """
            UPDATE it_ticket
               SET impact = %s, urgency = %s, priority = %s
             WHERE id = %s
            """,
            (impact, urgency, priority, ticket_id),
        )

    cr.execute('DROP TABLE it_ticket_migration_backup')
    _logger.info(
        'it_ticket: impacto y urgencia reconstruidos para %s tickets.', len(rows)
    )


def _restore_requires_asset(cr, env):
    """Devuelve requires_asset a lo que el usuario había definido."""
    if not _table_exists(cr, 'it_catalog_migration_backup'):
        return

    cr.execute(
        """
        UPDATE it_catalog c
           SET requires_asset = b.requires_asset
          FROM it_catalog_migration_backup b
         WHERE c.id = b.id
        """
    )
    restored = cr.rowcount
    cr.execute('DROP TABLE it_catalog_migration_backup')
    _logger.info('it_catalog: requires_asset repuesto en %s registros.', restored)


def _relink_ticket_lines(cr):
    """La línea pasó de tener una asignación a tener varias.

    El vínculo se invierte: ahora lo guarda la asignación en ticket_line_id.
    """
    cr.execute(
        """
        SELECT 1 FROM information_schema.columns
         WHERE table_name = 'it_ticket_line' AND column_name = 'assignment_id'
        """
    )
    if not cr.fetchone():
        return

    cr.execute(
        """
        UPDATE it_assignment a
           SET ticket_line_id = l.id
          FROM it_ticket_line l
         WHERE l.assignment_id = a.id
           AND a.ticket_line_id IS NULL
        """
    )
    _logger.info('it_assignment: %s líneas revinculadas.', cr.rowcount)


def _renumber_placeholder_names(env):
    """Renumera lo que quedó llamado «Nuevo» por el bug de las secuencias."""
    for model, code in [('it.ticket', 'it.ticket'),
                        ('it.assignment', 'it.assignment'),
                        ('it.asset', 'it.asset')]:
        records = env[model].with_context(active_test=False).search([
            ('name', 'in', ['Nuevo', 'New', False])
        ], order='id')

        for record in records:
            number = env['ir.sequence'].next_by_code(code)
            if number:
                record.name = number

        if records:
            _logger.info('%s: %s registros renumerados.', model, len(records))


def _recompute_derived_fields(env):
    """Recalcula lo que ahora se deriva en vez de escribirse a mano."""
    assets = env['it.asset'].with_context(active_test=False).search([])
    if assets:
        assets._compute_current_assignment()
        assets.flush()
        _logger.info('it.asset: tenencia recalculada en %s unidades.', len(assets))

    lines = env['it.ticket.line'].search([])
    if lines:
        lines._compute_state()
        lines.flush()
        _logger.info('it.ticket.line: estado recalculado en %s líneas.', len(lines))

    tickets = env['it.ticket'].with_context(active_test=False).search([])
    if tickets:
        tickets._compute_sla_status()
        tickets.flush()
        _logger.info('it.ticket: SLA recalculado en %s tickets.', len(tickets))
