from odoo import models, fields

class ResPartner(models.Model):
    _inherit = 'res.partner'

    float_split_value = fields.Float(string="Valor división")
    float_split_value_percentage = fields.Float(string="Porcentaje división")