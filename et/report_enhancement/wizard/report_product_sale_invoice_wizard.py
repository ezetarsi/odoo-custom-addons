# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError
import math
import re
from datetime import timedelta, date
import logging
_logger = logging.getLogger(__name__)

class ReportProductSaleInvoiceWizard(models.TransientModel):
    _name = 'report.product.sale.invoice.wizard'
    _description = 'Wizard: Reporte de Productos por Factura de Venta'

    partner_id = fields.Many2one('res.partner', string='Cliente', required=True)
    temporada = fields.Selection(string='Temporada', selection=[
        ('t_nino_2026', 'Temporada Niño 2026'),
        ('t_nav_2026', 'Temporada Navidad 2026'),
    ], required=True, default='t_nino_2026', help='Seleccionar la temporada para el reporte')  
    date_from = fields.Date(string='Desde')
    date_to = fields.Date(string='Hasta')


    @api.onchange('temporada')
    def _onchange_temporada(self):
        if self.temporada:
            date_from, date_to = self._get_temporada_dates()
            self.date_from = date_from
            self.date_to = date_to
        else:
            self.date_from = False
            self.date_to = False

    def _get_temporada_dates(self):
        # Ajustá estas fechas según las fechas reales de cada temporada.
        temporadas = {
            't_nino_2026': (
                date(2026, 3, 1),
                date(2026, 9, 30),
            ),
            't_nav_2026': (
                date(2026, 10, 1),
                date(2027, 2, 28),
            ),
        }
        date_range = temporadas.get(self.temporada)
        if not date_range:
            raise UserError(
                _('No se encontró el rango de fechas de la temporada seleccionada.')
            )
        return date_range

    def action_generate_report(self):
        self.ensure_one()

        if not self.partner_id:
            raise UserError(_('Por favor, seleccione un cliente.'))

        if not self.temporada:
            raise UserError(_('Por favor, seleccione una temporada.'))

        date_from, date_to = self._get_temporada_dates()
        self.date_from = date_from
        self.date_to = date_to
        selected_partner = self.partner_id
        partner_id = selected_partner.commercial_partner_id
        if selected_partner.id != partner_id.id:
            partner_shipping_id = selected_partner
        else:
            partner_shipping_id = False

        self.env['report.product.sale.invoice'].generate_report(
            temporada=self.temporada,
            date_from=date_from,
            date_to=date_to,
            partner_id=partner_id.id,
            partner_shipping_id=(
                partner_shipping_id.id
                if partner_shipping_id
                else False
            ),
        )

        action = self.env.ref('report_enhancement.action_report_product_sale_invoice').read()[0]
        domain = [
            ('user_id', '=', self.env.uid),
            ('partner_id', '=', partner_id.id),
            ('temporada', '=', self.temporada),
        ]
        if partner_shipping_id:
            domain.append(
                (
                    'partner_shipping_ids',
                    'in',
                    [partner_shipping_id.id],
                )
            )

        action['domain'] = domain
        action['context'] = {
            'create': False,
            'edit': False,
            'delete': False,
        }
        return action