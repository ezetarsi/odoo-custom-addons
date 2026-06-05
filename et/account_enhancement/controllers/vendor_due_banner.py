# -*- coding: utf-8 -*-

import logging

from odoo import http
from odoo.http import request

_logger = logging.getLogger(__name__)


class VendorDueBannerController(http.Controller):

    @http.route('/vendor_due_banner/current', type='json', auth='user')
    def vendor_due_banner_current(self):
        user = request.env.user

        _logger.warning(
            "Vendor Due Banner controller llamado por user=%s id=%s",
            user.name,
            user.id
        )

        if not user.has_group('account_enhancement.group_special_vendor_due_notifications'):
            _logger.warning(
                "Usuario %s NO tiene grupo account_enhancement.group_special_vendor_due_notifications",
                user.name
            )
            return {
                'show': False,
                'message': '',
            }

        payload = request.env['account.move'].sudo()._get_vendor_due_banner_payload()

        _logger.warning("Vendor Due Banner controller payload=%s", payload)

        return payload