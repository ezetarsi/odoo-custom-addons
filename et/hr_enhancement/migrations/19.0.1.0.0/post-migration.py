# -*- coding: utf-8 -*-
"""Post-migración de hr_enhancement a 19.0.1.0.0 (base de producción v15).

Corre DESPUÉS de cargar los modelos del módulo, cuando
`hr_version.employee_type` ya acepta 'eventual' (models/hr_version.py).

Qué hace:

1. Repone el tipo EVENTUAL. Lee la tabla auxiliar
   `hr_enhancement_mig19_eventual` que llenó la pre-migración y escribe
   `employee_type = 'eventual'` en TODAS las versiones (hr_version) de esos
   empleados, activas o archivadas. Deja en el log el conteo antes y
   después, y avisa si algún empleado resguardado no tiene versiones.
   Si la tabla no existe -la columna vieja ya no estaba al migrar- no
   escribe nada: solo informa cuántas versiones quedaron como eventual y
   cuántos empleados tienen marcas tomadas como eventual sin serlo en su
   versión, para revisarlos a mano. No se corrige solo desde las marcas
   porque la foto de la marca puede ser de cuando la persona tenía otro tipo.

2. Completa `hr_attendance.date` (campo nativo, obligatorio) en las jornadas
   registradas solo con la salida (`check_in` vacío): el cálculo nativo les
   pone la fecha del día en que se calculó. Se copia `check_in_date`, el día
   local que calcula este módulo, que es lo mismo que hace ahora
   `hr.attendance._compute_date`.

La tabla auxiliar NO se borra: es el respaldo para revisar el resultado. Una
vez validado se puede eliminar con `DROP TABLE hr_enhancement_mig19_eventual`.

Idempotente: se puede correr más de una vez sin duplicar ni pisar datos.
SQL plano, sin openupgradelib.

IMPORTANTE: probarlo primero sobre una COPIA de la base ya migrada a 19 y
revisar los conteos que deja en el log antes de hacerlo en producción.
"""

import logging

_logger = logging.getLogger(__name__)

# La misma constante está en pre-migration.py
TABLA_EVENTUALES = 'hr_enhancement_mig19_eventual'


def _table_exists(cr, table):
    cr.execute("""
        SELECT 1
          FROM information_schema.tables
         WHERE table_schema = current_schema()
           AND table_name = %s
    """, (table,))
    return bool(cr.fetchone())


def _column_exists(cr, table, column):
    cr.execute("""
        SELECT 1
          FROM information_schema.columns
         WHERE table_schema = current_schema()
           AND table_name = %s
           AND column_name = %s
    """, (table, column))
    return bool(cr.fetchone())


def _count_eventual_versions(cr):
    """(versiones, empleados) con tipo eventual."""
    cr.execute("""
        SELECT count(*), count(DISTINCT employee_id)
          FROM hr_version
         WHERE employee_type = 'eventual'
    """)
    return cr.fetchone()


def _report_attendance_snapshot(cr):
    """Empleados con marcas tomadas como eventual y versión que no lo es."""
    if not _column_exists(cr, 'hr_attendance', 'employee_type'):
        return

    cr.execute("""
        SELECT count(DISTINCT a.employee_id)
          FROM hr_attendance a
         WHERE a.employee_type = 'eventual'
           AND NOT EXISTS (
                SELECT 1
                  FROM hr_version v
                 WHERE v.employee_id = a.employee_id
                   AND v.employee_type = 'eventual')
    """)
    sospechosos = cr.fetchone()[0]

    if sospechosos:
        _logger.warning(
            'hr_enhancement 19: %s empleados tienen asistencias registradas '
            'como eventual pero ninguna versión eventual. Revisar a mano '
            'contra la base v15.', sospechosos)


def _restore_eventual_employees(cr):
    if not _column_exists(cr, 'hr_version', 'employee_type'):
        _logger.warning(
            'hr_enhancement 19: no existe hr_version.employee_type; no se '
            'puede reponer el tipo eventual.')
        return

    versiones, empleados = _count_eventual_versions(cr)

    _logger.info(
        'hr_enhancement 19: antes de reponer, %s versiones de %s empleados '
        'son eventual.', versiones, empleados)

    if not _table_exists(cr, TABLA_EVENTUALES):
        _logger.warning(
            'hr_enhancement 19: no existe %s (la pre-migración no encontró '
            'hr_employee.employee_type). No se repone nada.',
            TABLA_EVENTUALES)
        _report_attendance_snapshot(cr)
        return

    cr.execute("SELECT count(*) FROM %s" % TABLA_EVENTUALES)
    resguardados = cr.fetchone()[0]

    cr.execute("""
        SELECT count(*)
          FROM %s t
         WHERE NOT EXISTS (
                SELECT 1 FROM hr_version v WHERE v.employee_id = t.employee_id)
    """ % TABLA_EVENTUALES)
    sin_version = cr.fetchone()[0]

    cr.execute("""
        UPDATE hr_version v
           SET employee_type = 'eventual'
          FROM %s t
         WHERE v.employee_id = t.employee_id
           AND v.employee_type IS DISTINCT FROM 'eventual'
    """ % TABLA_EVENTUALES)
    actualizadas = cr.rowcount

    versiones, empleados = _count_eventual_versions(cr)

    _logger.info(
        'hr_enhancement 19: %s eventuales resguardados, %s versiones '
        'corregidas. Ahora %s versiones de %s empleados son eventual.',
        resguardados, actualizadas, versiones, empleados)

    if sin_version:
        _logger.warning(
            'hr_enhancement 19: %s empleados resguardados como eventual no '
            'tienen ninguna versión en hr_version; quedaron sin tipo.',
            sin_version)

    _report_attendance_snapshot(cr)


def _fix_attendance_date_without_check_in(cr):
    for columna in ('date', 'check_in', 'check_in_date'):
        if not _column_exists(cr, 'hr_attendance', columna):
            return

    cr.execute("""
        UPDATE hr_attendance
           SET date = check_in_date
         WHERE check_in IS NULL
           AND check_in_date IS NOT NULL
           AND date IS DISTINCT FROM check_in_date
    """)

    if cr.rowcount:
        _logger.info(
            'hr_enhancement 19: fecha nativa corregida en %s asistencias '
            'registradas sin entrada.', cr.rowcount)


def migrate(cr, version):
    if not version:
        # Instalación nueva: no hay datos que migrar
        return

    _restore_eventual_employees(cr)
    _fix_attendance_date_without_check_in(cr)
