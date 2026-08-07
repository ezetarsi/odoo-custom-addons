# models/hr_manager.py
from odoo import models, fields, api


class HrManager(models.Model):
    _name = 'hr.manager'
    _description = 'Gerente'
    _rec_name = 'name'

    name = fields.Char(string='Nombre', required=True)
    email = fields.Char(string='Correo electrónico')
    phone = fields.Char(string='Teléfono')
    active = fields.Boolean(default=True)