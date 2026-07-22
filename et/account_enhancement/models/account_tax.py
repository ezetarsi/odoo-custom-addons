 # -*- coding: utf-8 -*-
from odoo import fields, models


class AccountTax(models.Model):
    _inherit = 'account.tax'

    def get_partner_alicuota_percepcion(self, partner, date):
        self.ensure_one()

        if not partner or not date:
            return 0.0

        date_value = fields.Date.to_date(date)
        date_key = fields.Date.to_string(date_value)
        # Esta caché existe únicamente durante el cálculo actual.
        cache = self.env.context.get('_partner_alicuota_percepcion_cache')
        cache_key = (self.id, partner.id, date_key, self.company_id.id or self.env.company.id)

        if cache is not None and cache_key in cache:
            return cache[cache_key]

        arba = self.get_partner_alicuot(partner, date_value)
        if arba and arba.exclusion_percepcion:
            result = 0.0
        else:
            result = ((arba.alicuota_percepcion or 0.0) / 100.0 if arba else 0.0)

        if cache is not None:
            cache[cache_key] = result
        return result