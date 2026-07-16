from odoo import models, fields, api
from odoo.exceptions import ValidationError

class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'
    _description = 'Configuración de Horario Laboral'

    hour_start_day_check = fields.Float(string="Hora Inicio (Marcado) del Diurno", required=True, default=8.0)
    hour_end_day_check = fields.Float(string="Hora Fin (Marcado) del Diurno", required=True, default=17.0)
    hour_start_night_check = fields.Float(string="Hora Inicio (Marcado) del Nocturno", required=True, default=20.0)
    hour_end_night_check = fields.Float(string="Hora Fin (Marcado) del Nocturno", required=True, default=6.0)
    
    hour_start_day_check_employee = fields.Float(string="Hora Inicio (Marcado) del Diurno (Empleado)", required=True, default=8.0)
    hour_end_day_check_employee = fields.Float(string="Hora Fin (Marcado) del Diurno (Empleado)", required=True, default=17.0)
    portal_seb_password = fields.Char(string="Contraseña de acceso a la tienda", help="Contraseña para acceder a la tienda", required=True, default="Sebigus2026")
    
    def set_values(self):
        super(ResConfigSettings, self).set_values()
        self.env['ir.config_parameter'].sudo().set_param('hr_enhancement.hour_start_day_check', self.hour_start_day_check)
        self.env['ir.config_parameter'].sudo().set_param('hr_enhancement.hour_end_day_check', self.hour_end_day_check)
        self.env['ir.config_parameter'].sudo().set_param('hr_enhancement.hour_start_night_check', self.hour_start_night_check)
        self.env['ir.config_parameter'].sudo().set_param('hr_enhancement.hour_end_night_check', self.hour_end_night_check)
        self.env['ir.config_parameter'].sudo().set_param('hr_enhancement.hour_start_day_check_employee', self.hour_start_day_check_employee)
        self.env['ir.config_parameter'].sudo().set_param('hr_enhancement.hour_end_day_check_employee', self.hour_end_day_check_employee)
        self.env['ir.config_parameter'].sudo().set_param('hr_enhancement.portal_seb_password', self.portal_seb_password)

    def get_values(self):
        res = super(ResConfigSettings, self).get_values()
        res.update({
            'hour_start_day_check': float(self.env['ir.config_parameter'].sudo().get_param('hr_enhancement.hour_start_day_check', default=8.0)),
            'hour_end_day_check': float(self.env['ir.config_parameter'].sudo().get_param('hr_enhancement.hour_end_day_check', default=17.0)),
            'hour_start_night_check': float(self.env['ir.config_parameter'].sudo().get_param('hr_enhancement.hour_start_night_check', default=20.0)),
            'hour_end_night_check': float(self.env['ir.config_parameter'].sudo().get_param('hr_enhancement.hour_end_night_check', default=6.0)),
            'hour_start_day_check_employee': float(self.env['ir.config_parameter'].sudo().get_param('hr_enhancement.hour_start_day_check_employee', default=8.0)),
            'hour_end_day_check_employee': float(self.env['ir.config_parameter'].sudo().get_param('hr_enhancement.hour_end_day_check_employee', default=17.0)),
            'portal_seb_password': self.env['ir.config_parameter'].sudo().get_param('hr_enhancement.portal_seb_password', default="Sebigus2026"),
        })
        return res