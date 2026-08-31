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

    attendance_report_email = fields.Char(
        string="Correo del reporte semanal de asistencias",
        default="rrhh@sebigus.com.ar",
        help="A dónde llega el Excel de la semana pasada, todos los lunes. "
             "Para varios destinatarios, separarlos con coma."
    )

    def action_send_weekly_attendance_report(self):
        """Manda ahora el reporte de la semana pasada, sin esperar al lunes."""
        self.ensure_one()

        Wizard = self.env['hr.report.attendance.wizard']
        desde, hasta = Wizard._semana_anterior()
        enviados = Wizard._cron_send_weekly_report()

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Reporte semanal enviado',
                'message': 'Del %s al %s: %s asistencias enviadas a %s.' % (
                    desde.strftime('%d/%m/%Y'), hasta.strftime('%d/%m/%Y'),
                    enviados, self.attendance_report_email),
                'type': 'success',
                'sticky': False,
            },
        }

    def set_values(self):
        super(ResConfigSettings, self).set_values()
        self.env['ir.config_parameter'].sudo().set_param('hr_enhancement.hour_start_day_check', self.hour_start_day_check)
        self.env['ir.config_parameter'].sudo().set_param('hr_enhancement.hour_end_day_check', self.hour_end_day_check)
        self.env['ir.config_parameter'].sudo().set_param('hr_enhancement.hour_start_night_check', self.hour_start_night_check)
        self.env['ir.config_parameter'].sudo().set_param('hr_enhancement.hour_end_night_check', self.hour_end_night_check)
        self.env['ir.config_parameter'].sudo().set_param('hr_enhancement.hour_start_day_check_employee', self.hour_start_day_check_employee)
        self.env['ir.config_parameter'].sudo().set_param('hr_enhancement.hour_end_day_check_employee', self.hour_end_day_check_employee)
        self.env['ir.config_parameter'].sudo().set_param('hr_enhancement.portal_seb_password', self.portal_seb_password)
        self.env['ir.config_parameter'].sudo().set_param('hr_enhancement.attendance_report_email', self.attendance_report_email)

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
            'attendance_report_email': self.env['ir.config_parameter'].sudo().get_param('hr_enhancement.attendance_report_email', default="rrhh@sebigus.com.ar"),
        })
        return res