from odoo import models, fields, api
from odoo.exceptions import ValidationError

from .purchase_internal_request import (
    INSUMO_CATEGORY_PARAM,
    DEFAULT_INSUMO_CATEGORY_ID,
)

class ResConfigSettings(models.TransientModel):
    # Sin `_description`: en un `_inherit` le cambiaba la descripción al
    # modelo nativo de Ajustes para toda la base.
    _inherit = 'res.config.settings'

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

    # Se elige de la lista y no se tipea el id: es un dato de esta base, y
    # un número mal copiado dejaría el buscador de insumos vacío sin decir
    # por qué.
    purchase_request_insumo_categ_id = fields.Many2one(
        'product.category',
        string="Categoría de insumos",
        help="En una compra de insumos, el portal solo ofrece productos de "
             "esta categoría y de todas sus subcategorías. Vacío = se "
             "ofrece todo lo que la empresa compra."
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
        self.env['ir.config_parameter'].sudo().set_param(INSUMO_CATEGORY_PARAM, self.purchase_request_insumo_categ_id.id or 0)

    def _get_insumo_category_id(self):
        """La categoría de insumos guardada, si todavía existe.

        Se comprueba antes de devolverla: un Many2one apuntando a un
        registro borrado hace que la pantalla de Ajustes ni abra.
        """
        valor = self.env['ir.config_parameter'].sudo().get_param(
            INSUMO_CATEGORY_PARAM, DEFAULT_INSUMO_CATEGORY_ID)

        try:
            categoria_id = int(valor or 0)
        except (TypeError, ValueError):
            return False

        if not categoria_id:
            return False

        return self.env['product.category'].browse(categoria_id).exists().id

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
            'purchase_request_insumo_categ_id': self._get_insumo_category_id(),
        })
        return res