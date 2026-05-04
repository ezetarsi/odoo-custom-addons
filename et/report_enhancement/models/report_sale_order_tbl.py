from odoo import fields, models, tools, api
from odoo.exceptions import AccessError
import logging
_logger = logging.getLogger(__name__)

class ReportSaleOrderTbl(models.Model):
    _name = "report.sale.order.tbl"
    _auto = False
    _description = "Reporte de ventas 2026"

    order_id = fields.Many2one('sale.order', string='Pedido', readonly=True)
    partner = fields.Many2one('res.partner', string='Cliente', readonly=True)    
    fecha = fields.Date(string='Fecha', readonly=True)
    currency_id = fields.Many2one('res.currency', string='Moneda', readonly=True)
    bultos = fields.Float(string='Bultos', readonly=True)
    importe_pedido = fields.Monetary(string='Importe Pedido', readonly=True, currency_field='currency_id')
    importe_facturado = fields.Monetary(string='Importe Facturado', readonly=True, currency_field='currency_id')
    importe_pendiente = fields.Monetary(string='Importe Pendiente', readonly=True, currency_field='currency_id')
    bultos_entregados = fields.Float(string='Bultos Entregados', readonly=True)
    rubros_ids = fields.Many2many(
        comodel_name='product.category',
        relation='report_sale_order_cat_rel',
        column1='report_id',
        column2='category_id',
        string='Rubros',
        readonly=True,
    )
    company_id = fields.Many2one('res.company', string='Compañía', readonly=True)


    @api.model
    def action_refresh_sql(self, *args, **kwargs):
        self.env.cr.execute("SELECT count(*) FROM report_sale_order_tbl;")
        before_count = self.env.cr.fetchone()[0]
        self.env.cr.execute("SELECT public.refresh_report_sale_order();")
        self.env.cr.execute("SELECT count(*) FROM report_sale_order_tbl;")
        after_count = self.env.cr.fetchone()[0]
        _logger.info(f"Refreshed report_sale_order: before_count={before_count}, after_count={after_count}")
        self.env.cr.commit()
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def init(self):
        cr = self.env.cr
        cr.execute("SELECT public.refresh_report_sale_order();")
        self.env.cr.commit()
        cr.execute(f"""
            CREATE OR REPLACE VIEW {self._table} AS
            SELECT 
                id,
                order_id,
                partner,
                fecha,
                currency_id,
                bultos,
                importe_pedido,
                importe_facturado,
                importe_pendiente,
                bultos_entregados,
                company_id
            FROM report_sale_order_tbl;
        """)