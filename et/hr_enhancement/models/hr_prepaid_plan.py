# -*- coding: utf-8 -*-
"""Obras sociales y prepagas.

Catálogo propio en vez de un campo de texto libre en la ficha: escrito a
mano, la misma obra social termina cargada de cinco formas distintas y no
hay manera de agrupar ni de exportar para la liquidación.

Lleva dos códigos a propósito:

* `code` es el interno, el que usa RR.HH. en sus planillas.
* `rnos` es el oficial del Registro Nacional de Obras Sociales, que es el
  que piden AFIP y la Superintendencia. Queda vacío para que lo carguen
  del padrón oficial: inventarlo sería peor que dejarlo en blanco, porque
  un RNOS equivocado viaja a una presentación.
"""

from odoo import models, fields, api
from odoo.exceptions import ValidationError


class HrPrepaidPlan(models.Model):
    _name = 'hr.prepaid.plan'
    _description = 'Obra Social / Prepaga'
    _order = 'name'

    name = fields.Char(string='Nombre', required=True, index=True)
    code = fields.Char(
        string='Código interno',
        help='El código con el que RR.HH. la identifica en sus planillas.')
    rnos = fields.Char(
        string='Código RNOS',
        help='Código del Registro Nacional de Obras Sociales. Es el que '
             'piden AFIP y la Superintendencia de Servicios de Salud; se '
             'carga del padrón oficial.')
    is_prepaid = fields.Boolean(
        string='Es prepaga',
        help='Marcado, es una empresa de medicina prepaga. Sin marcar, es '
             'una obra social sindical o estatal.')
    notes = fields.Text(string='Observaciones')
    active = fields.Boolean(string='Activo', default=True)

    @api.constrains('code')
    def _check_unique_code(self):
        """El código interno no se puede repetir.

        Se valida acá y no con una restricción SQL porque el campo es
        opcional: en la base el vacío queda como cadena vacía, y una clave
        única lo tomaría como repetido en cuanto haya dos sin código.
        """
        for record in self:
            code = (record.code or '').strip()

            if not code:
                continue

            if self.search_count([
                    ('id', '!=', record.id),
                    ('code', '=ilike', code),
            ]):
                raise ValidationError(
                    'Ya hay una obra social con el código interno "%s".'
                    % code)

    # Odoo 19: sin `name_get`. La búsqueda por código en los desplegables
    # la da `_rec_names_search`.
    _rec_names_search = ['name', 'code']

    @api.depends('code', 'name')
    def _compute_display_name(self):
        """Muestra el código adelante cuando lo tiene: es como la buscan."""
        for record in self:
            record.display_name = (
                '[%s] %s' % (record.code, record.name) if record.code
                else record.name)
