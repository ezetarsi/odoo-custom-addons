# -*- coding: utf-8 -*-

from odoo import http
from odoo.http import request


class VendorDueBannerController(http.Controller):

    @http.route('/vendor_due_banner/current', type='json', auth='user')
    def vendor_due_banner_current(self):
        user = request.env.user

        if not user.has_group('vendor_due_banner.group_special_vendor_due_notifications'):
            return {
                'show': False,
                'message': '',
            }

        payload = request.env['account.move'].sudo()._get_vendor_due_banner_payload()

        return payload