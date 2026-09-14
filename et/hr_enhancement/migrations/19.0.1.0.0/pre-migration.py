# -*- coding: utf-8 -*-
"""Pre-migración de hr_enhancement a 19.0.1.0.0 (base de producción v15).

Corre ANTES de cargar los modelos del módulo, con hr y hr_attendance ya
actualizados a 19.

Qué hace, en este orden:

1. Resguarda los empleados EVENTUALES. En v15 `employee_type` era una
   columna de hr_employee; en 19 vive en hr_version. Si la columna vieja
   todavía está, copia los ids con valor 'eventual' a la tabla auxiliar
   `hr_enhancement_mig19_eventual`, que después usa la post-migración para
   escribir el valor en todas las versiones de esos empleados. Se resguarda
   acá porque, hasta que se cargue models/hr_version.py, 'eventual' no está
   en la selección de hr.version y el valor puede perderse o quedar en el
   default ('employee').
   Si la columna ya no existe (la migración del núcleo la quitó) no hace
   nada; la post-migración deja en el log qué revisar.

2. Renombra la columna `hr_employee.wage` a `current_wage`. El campo del
   módulo se renombró para no tapar el `wage` nativo de hr.version. Solo si
   existe `wage` y todavía no existe `current_wage`; si están las dos, no
   toca nada y lo avisa en el log.

Idempotente: se puede correr más de una vez sin duplicar ni pisar datos.
SQL plano, sin openupgradelib.

IMPORTANTE: probarlo primero sobre una COPIA de la base ya migrada a 19 y
revisar los conteos que deja en el log antes de hacerlo en producción.
"""

import logging

_logger = logging.getLogger(__name__)

# La misma constante está en post-migration.py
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


def _save_eventual_employees(cr):
    if not _column_exists(cr, 'hr_employee', 'employee_type'):
        _logger.info(
            'hr_enhancement 19: la columna hr_employee.employee_type ya no '
            'existe, no hay eventuales para resguardar desde la ficha.')
        return

    cr.execute("""
        CREATE TABLE IF NOT EXISTS %s (
            employee_id integer PRIMARY KEY
        )
    """ % TABLA_EVENTUALES)

    cr.execute("""
        INSERT INTO %s (employee_id)
        SELECT id
          FROM hr_employee
         WHERE employee_type = 'eventual'
        ON CONFLICT (employee_id) DO NOTHING
    """ % TABLA_EVENTUALES)
    nuevos = cr.rowcount

    cr.execute("SELECT count(*) FROM %s" % TABLA_EVENTUALES)
    total = cr.fetchone()[0]

    _logger.info(
        'hr_enhancement 19: eventuales resguardados en %s: %s nuevos, %s en '
        'total.', TABLA_EVENTUALES, nuevos, total)


def _rename_wage_column(cr):
    if not _column_exists(cr, 'hr_employee', 'wage'):
        _logger.info(
            'hr_enhancement 19: no existe hr_employee.wage, no hay columna '
            'que renombrar.')
        return

    if _column_exists(cr, 'hr_employee', 'current_wage'):
        _logger.warning(
            'hr_enhancement 19: existen hr_employee.wage y '
            'hr_employee.current_wage a la vez; no se renombra nada. Revisar '
            'a mano cuál tiene el sueldo vigente.')
        return

    cr.execute('ALTER TABLE hr_employee RENAME COLUMN wage TO current_wage')

    _logger.info(
        'hr_enhancement 19: columna hr_employee.wage renombrada a '
        'current_wage.')


def migrate(cr, version):
    if not version:
        # Instalación nueva: no hay datos que migrar
        return

    _save_eventual_employees(cr)
    _rename_wage_column(cr)
