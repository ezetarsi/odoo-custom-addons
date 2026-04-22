from odoo import models

class AccountTax(models.Model):
    _inherit = 'account.tax'

    def get_partner_alicuota_percepcion(self, partner, date):
        self.ensure_one()

        if partner and date:
            arba = self.get_partner_alicuot(partner, date)

            if arba and arba.exclusion_percepcion:
                return 0.0

            return (arba.alicuota_percepcion or 0.0) / 100.0
        return 0.0