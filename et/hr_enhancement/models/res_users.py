# -*- coding: utf-8 -*-
from odoo import api, models


class ResUsers(models.Model):
    _inherit = 'res.users'

    # El empleado que nace desde el usuario solo trae nombre, compañía y los
    # datos que sincroniza Odoo; el DNI se carga después en la ficha del
    # empleado, que lo pide al guardar. Ver `hr.employee._check_dni_required`.

    def action_create_employee(self):
        return super(
            ResUsers, self.with_context(hr_enhancement_dni_optional=True)
        ).action_create_employee()

    @api.model_create_multi
    def create(self, vals_list):
        # Mismo caso que el botón: usuario creado con «crear empleado» tildado
        if any(vals.get('create_employee') for vals in vals_list):
            return super(
                ResUsers, self.with_context(hr_enhancement_dni_optional=True)
            ).create(vals_list)
        return super().create(vals_list)
