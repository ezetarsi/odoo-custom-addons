from odoo import http, _
import time
from odoo.http import request

class SebigusPortal(http.Controller):

    @http.route('/sebigus-portal', type='http', auth='public', website=True,  csrf=False, methods=['GET','POST'])
    def shop_gate(self, **post):
        msg = None
        if request.httprequest.method == 'POST':
            pwd_cfg = request.env['ir.config_parameter'].sudo().get_param('hr_enhancement.sebigus_portal_password') or ''
            if (post.get('password') or '') == pwd_cfg:
                request.session['sebigus_portal_ok'] = True
                request.session['sebigus_portal_until'] = time.time() + (5 * 60 * 60)  # 5 horas
                return request.redirect('/sebigus-internal')
            msg = _("Contraseña incorrecta. Intenta de nuevo.")
        return request.render('hr_enhancement.sebigus_portal', {'msg': msg})