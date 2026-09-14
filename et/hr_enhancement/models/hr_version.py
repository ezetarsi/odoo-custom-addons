# -*- coding: utf-8 -*-
"""Extensión de `hr.version` (Odoo 19).

Desde 19 los datos laborales del empleado -tipo, puesto, departamento,
sueldo- viven en `hr.version`, y `hr.employee` los lee por delegación
(`_inherits = {'hr.version': 'version_id'}`), siempre de la versión vigente.

El valor 'eventual' de `employee_type` tiene que agregarse ACÁ y no en
hr.employee: redefinir el campo en el empleado con solo `selection_add` lo
deja sin selección base y el registro no carga. Agregado en la versión, el
empleado lo sigue leyendo, escribiendo y filtrando igual que antes.

Ojo: escribir `employee_type` desde la ficha modifica la versión vigente;
las versiones anteriores conservan el tipo que tenían.
"""

from odoo import fields, models


class HrVersion(models.Model):
    _inherit = 'hr.version'

    employee_type = fields.Selection(
        selection_add=[('eventual', 'Eventual')],
        ondelete={'eventual': 'set default'},
    )
