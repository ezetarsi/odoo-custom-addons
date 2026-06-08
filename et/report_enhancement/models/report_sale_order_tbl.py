from odoo import fields, models, api
import logging

_logger = logging.getLogger(__name__)


class ReportSaleOrderTbl(models.Model):
    _name = "report.sale.order.tbl"
    _table = "report_sale_order_tbl"
    _auto = False
    _description = "Reporte de ventas 2026"

    order_id = fields.Many2one(
        'sale.order',
        string='Pedido',
        readonly=True,
    )

    partner = fields.Many2one(
        'res.partner',
        string='Cliente',
        readonly=True,
    )

    fecha = fields.Date(
        string='Fecha',
        readonly=True,
    )
    
    payment_term_id = fields.Many2one(
        'account.payment.term',
        string='Condición de Pago',
        readonly=True,
    )
    
    pricelist_id = fields.Many2one(
        'product.pricelist',
        string='Lista de Precios',
        readonly=True,
    )

    currency_id = fields.Many2one(
        'res.currency',
        string='Moneda',
        readonly=True,
    )

    bultos = fields.Float(
        string='Bultos',
        readonly=True,
    )

    bultos_entregados = fields.Float(
        string='Bultos Entregados',
        readonly=True,
    )
    
    importe_pedido = fields.Monetary(
        string='Importe Pedido',
        readonly=True,
        currency_field='currency_id',
    )

    importe_facturado = fields.Monetary(
        string='Importe Facturado',
        readonly=True,
        currency_field='currency_id',
    )

    importe_pendiente = fields.Monetary(
        string='Importe Pendiente',
        readonly=True,
        currency_field='currency_id',
    )

    imp_juguetes_pedido = fields.Monetary(
        string='Importe Juguetes Pedido',
        readonly=True,
        currency_field='currency_id',
    )

    imp_juguetes_facturado = fields.Monetary(
        string='Importe Juguetes Facturado',
        readonly=True,
        currency_field='currency_id',
    )
    
    imp_maquillaje_pedido = fields.Monetary(
        string='Importe Maquillaje Pedido',
        readonly=True,
        currency_field='currency_id',
    )
    
    imp_maquillaje_facturado = fields.Monetary(
        string='Importe Maquillaje Facturado',
        readonly=True,
        currency_field='currency_id',
    )
    
    imp_rodados_pedido = fields.Monetary(
        string='Importe Rodados Pedido',
        readonly=True,
        currency_field='currency_id',
    )
    
    imp_rodados_facturado = fields.Monetary(
        string='Importe Rodados Facturado',
        readonly=True,
        currency_field='currency_id',
    )
    
    imp_pelotas_pedido = fields.Monetary(
        string='Importe Pelotas Pedido',
        readonly=True,
        currency_field='currency_id',
    )
    
    imp_pelotas_facturado = fields.Monetary(
        string='Importe Pelotas Facturado',
        readonly=True,
        currency_field='currency_id',
    )
    
    imp_inflables_pedido = fields.Monetary(
        string='Importe Inflables Pedido',
        readonly=True,
        currency_field='currency_id',
    )
    
    imp_inflables_facturado = fields.Monetary(
        string='Importe Inflables Facturado',
        readonly=True,
        currency_field='currency_id',
    )

    imp_p_agua_pedido = fields.Monetary(
        string='Importe P. Agua Pedido',
        readonly=True,
        currency_field='currency_id',
    )
    
    imp_p_agua_facturado = fields.Monetary(
        string='Importe P. Agua Facturado',
        readonly=True,
        currency_field='currency_id',
    )
    
    imp_v_bateria_pedido = fields.Monetary(
        string='Importe V. Batería Pedido',
        readonly=True,
        currency_field='currency_id',
    )
    
    imp_v_bateria_facturado = fields.Monetary(
        string='Importe V. Batería Facturado',
        readonly=True,
        currency_field='currency_id',
    )
    
    imp_r_infantiles_pedido = fields.Monetary(
        string='Importe R. Infantiles Pedido',
        readonly=True,
        currency_field='currency_id',
    )
    
    imp_r_infantiles_facturado = fields.Monetary(
        string='Importe R. Infantiles Facturado',
        readonly=True,
        currency_field='currency_id',
    )
    
    imp_c_saltarines_pedido = fields.Monetary(
        string='Importe C. Saltarines Pedido',
        readonly=True,
        currency_field='currency_id',
    )
    
    imp_c_saltarines_facturado = fields.Monetary(
        string='Importe C. Saltarines Facturado',
        readonly=True,
        currency_field='currency_id',
    )


    rubros_ids = fields.Many2many(
        comodel_name='product.category',
        relation='report_sale_order_cat_rel',
        column1='report_id',
        column2='category_id',
        string='Rubros',
        readonly=True,
    )

    company_id = fields.Many2one(
        'res.company',
        string='Compañía',
        readonly=True,
    )
    
    user_id = fields.Many2one(
        'res.users',
        string='Comercial',
        readonly=True,
    )

    @api.model
    def action_refresh_sql(self, *args, **kwargs):
        self.env.cr.execute("SELECT count(*) FROM public.report_sale_order_tbl;")
        before_count = self.env.cr.fetchone()[0]

        self.env.cr.execute("SELECT public.refresh_report_sale_order();")

        self.env.cr.execute("SELECT count(*) FROM public.report_sale_order_tbl;")
        after_count = self.env.cr.fetchone()[0]

        _logger.info(
            "Refreshed report_sale_order: before_count=%s, after_count=%s",
            before_count,
            after_count,
        )

        return {
            'type': 'ir.actions.client',
            'tag': 'reload',
        }

    def init(self):
        """
        No crear VIEW acá porque report_sale_order_tbl ya es una TABLA física.
        El refresh se ejecuta desde el botón action_refresh_sql.
        """
        pass