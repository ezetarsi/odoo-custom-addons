# -*- coding: utf-8 -*-
"""IDs de lector de un empleado.

Una persona puede fichar en más de un establecimiento y cada lector la
identifica con su propio código, así que la relación es de uno a muchos.
Antes había un solo `id_lector` en la ficha y el segundo lugar de marcación
no tenía dónde anotarse.

El código se guarda tal cual lo manda el lector, con el prefijo de turno
incluido ('N12345678' es noche), porque es la clave exacta con la que
`hr.enhancement.api` resuelve la marca.
"""

from odoo import api, fields, models


class HrEmployeeReader(models.Model):
    _name = 'hr.employee.reader'
    _description = 'ID de lector del empleado'
    _order = 'employee_id, id'

    name = fields.Char(
        string='ID del Lector',
        required=True,
        index=True,
        help='Código con el que el lector identifica a la persona, tal cual '
             'lo envía. Si el turno es noche viene con la N adelante.',
    )
    employee_id = fields.Many2one(
        'hr.employee',
        string='Empleado',
        required=True,
        ondelete='cascade',
        index=True,
    )
    work_site_id = fields.Many2one(
        'hr.work.site',
        string='Establecimiento',
        help='Dónde está instalado este lector. Es informativo: la marca se '
             'resuelve por el código, no por la sede.',
    )
    notes = fields.Char(string='Observaciones')

    # Único a nivel sistema y no por empleado: si dos fichas comparten un
    # código, la marca del lector entra por la que aparezca primero y la
    # asistencia queda cargada en la persona equivocada.
    _sql_constraints = [
        ('unique_reader_code', 'UNIQUE(name)',
         'Ese ID de lector ya está asignado a otro empleado.'),
    ]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name'):
                vals['name'] = vals['name'].strip()

        return super().create(vals_list)

    def write(self, vals):
        if vals.get('name'):
            vals['name'] = vals['name'].strip()

        return super().write(vals)
