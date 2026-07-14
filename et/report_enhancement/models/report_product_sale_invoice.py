# models/report_customer_rubro.py
from odoo import models, fields, tools, api, _


class ReportProductSaleInvoice(models.Model):
    _name = 'report.product.sale.invoice'
    _description = 'Reporte de Productos por Factura de Venta'
    _order = 'id asc, product_id asc'
    
    user_id = fields.Many2one('res.users', 'Usuario', readonly=True)
    temporada = fields.Selection(
        selection=[
            ('t_nino_2026', 'Temporada Niño 2026'),
            ('t_nav_2026', 'Temporada Navidad 2026'),
        ],
        string='Temporada',
        readonly=True,
        index=True,
    )
    date_from = fields.Date(string='Desde')
    date_to = fields.Date(string='Hasta')
    partner_id = fields.Many2one('res.partner', 'Cliente', readonly=True)
    partner_shipping_id = fields.Many2one('res.partner', string='Dirección de entrega', readonly=True, index=True)
    product_id = fields.Many2one('product.product', 'Producto', readonly=True)
    rubro_id = fields.Many2one('product.category', 'Rubro', readonly=True)
    qty_requested = fields.Float('C. Pedidas', readonly=True)
    qty_delivered = fields.Float('C. Entregadas', readonly=True)
    qty_invoiced = fields.Float('C. Facturadas', readonly=True)
    qty_pending = fields.Float('C. Pendientes', readonly=True)
    sale_ids = fields.Many2many('sale.order', 'report_product_sale_invoice_sale_order_rel', 'report_id', 'sale_id', 
                                string='Pedidos de Venta', readonly=True)
    invoice_ids = fields.Many2many('account.move', 'report_product_sale_invoice_account_move_rel', 'report_id', 'invoice_id', 
                                string='Facturas de Venta', readonly=True)

    @api.model
    def generate_report(self, temporada, date_from, date_to,  partner_id, partner_shipping_id=None):
        user_id = self.env.uid
        cr = self.env.cr

        # ---------------------------------------------------------
        # Limpiar reporte anterior del usuario y compañía actual
        # ---------------------------------------------------------

        cr.execute("""
            DELETE FROM report_product_sale_invoice_sale_order_rel
            WHERE report_id IN (
                SELECT id
                FROM report_product_sale_invoice
                WHERE user_id = %s
            )
        """, (
            user_id,
        ))

        cr.execute("""
            DELETE FROM report_product_sale_invoice_account_move_rel
            WHERE report_id IN (
                SELECT id
                FROM report_product_sale_invoice
                WHERE user_id = %s
            )
        """, (
            user_id,
        ))

        cr.execute("""
            DELETE FROM report_product_sale_invoice
            WHERE user_id = %s
        """, (
            user_id,
        ))

        if partner_shipping_id:
            # ---------------------------------------------------------
            # Crear líneas agrupadas por producto
            # ---------------------------------------------------------

            cr.execute("""
                INSERT INTO report_product_sale_invoice (
                    user_id,
                    temporada,
                    date_from,
                    date_to,
                    partner_id,
                    product_id,
                    rubro_id,
                    qty_requested,
                    qty_delivered,
                    qty_invoiced,
                    qty_pending,
                    create_uid,
                    create_date,
                    write_uid,
                    write_date
                )
                SELECT
                    %s AS user_id,
                    %s AS temporada,
                    %s AS date_from,
                    %s AS date_to,
                    so.partner_id,
                    sol.product_id,
                    pt.categ_id AS rubro_id,

                    SUM(COALESCE(sol.product_uom_qty, 0))
                        AS qty_requested,

                    SUM(COALESCE(sol.qty_delivered, 0))
                        AS qty_delivered,

                    SUM(COALESCE(sol.qty_invoiced, 0))
                        AS qty_invoiced,

                    SUM(
                        GREATEST(
                            COALESCE(sol.product_uom_qty, 0)
                            - COALESCE(sol.qty_invoiced, 0),
                            0
                        )
                    ) AS qty_pending,

                    %s AS create_uid,
                    NOW() AS create_date,
                    %s AS write_uid,
                    NOW() AS write_date

                FROM sale_order_line sol

                INNER JOIN sale_order so
                    ON so.id = sol.order_id

                INNER JOIN product_product pp
                    ON pp.id = sol.product_id

                INNER JOIN product_template pt
                    ON pt.id = pp.product_tmpl_id

                WHERE so.partner_id = %s
                AND so.partner_shipping_id = %s
                AND so.state IN ('sale', 'done')
                AND so.date_order::date BETWEEN %s AND %s
                AND sol.product_id IS NOT NULL
                AND sol.display_type IS NULL

                GROUP BY
                    so.partner_id,
                    sol.product_id,
                    pt.categ_id

                ORDER BY
                    sol.product_id
            """, (
                user_id,
                temporada,
                date_from,
                date_to,
                user_id,
                user_id,
                partner_id,
                date_from,
                date_to,
            ))

            # ---------------------------------------------------------
            # Relacionar pedidos de venta con cada producto
            # ---------------------------------------------------------

            cr.execute("""
                INSERT INTO report_product_sale_invoice_sale_order_rel (
                    report_id,
                    sale_id
                )
                SELECT DISTINCT
                    report.id,
                    so.id
                FROM report_product_sale_invoice report

                INNER JOIN sale_order so
                    ON so.partner_id = report.partner_id
                    AND so.partner_shipping_id = report.partner_shipping_id

                INNER JOIN sale_order_line sol
                    ON sol.order_id = so.id
                AND sol.product_id = report.product_id

                WHERE report.user_id = %s
                AND report.partner_id = %s
                AND report.temporada = %s
                AND so.state IN ('sale', 'done')
                AND so.date_order::date BETWEEN %s AND %s
                AND sol.display_type IS NULL

                ON CONFLICT DO NOTHING
            """, (
                user_id,
                partner_id,
                temporada,
                date_from,
                date_to,
            ))

            # ---------------------------------------------------------
            # Relacionar facturas vinculadas a las líneas de venta
            # ---------------------------------------------------------

            cr.execute("""
                INSERT INTO report_product_sale_invoice_account_move_rel (
                    report_id,
                    invoice_id
                )
                SELECT DISTINCT
                    report.id,
                    am.id
                FROM report_product_sale_invoice report

                INNER JOIN sale_order so
                    ON so.partner_id = report.partner_id
                AND so.partner_shipping_id = report.partner_shipping_id

                INNER JOIN sale_order_line sol
                    ON sol.order_id = so.id
                AND sol.product_id = report.product_id

                INNER JOIN sale_order_line_invoice_rel invoice_rel
                    ON invoice_rel.order_line_id = sol.id

                INNER JOIN account_move_line aml
                    ON aml.id = invoice_rel.invoice_line_id

                INNER JOIN account_move am
                    ON am.id = aml.move_id

                WHERE report.user_id = %s
                AND report.partner_id = %s
                AND report.partner_shipping_id = %s
                AND report.temporada = %s
                AND so.state IN ('sale', 'done')
                AND so.date_order::date BETWEEN %s AND %s
                AND am.state = 'posted'
                AND am.move_type = 'out_invoice'

                ON CONFLICT DO NOTHING
            """, (
                user_id,
                partner_id,
                temporada,
                date_from,
                date_to,
            ))
            self.invalidate_cache()
            return True
        
        # ---------------------------------------------------------
        # Crear líneas agrupadas por producto
        # ---------------------------------------------------------

        cr.execute("""
            INSERT INTO report_product_sale_invoice (
                user_id,
                temporada,
                date_from,
                date_to,
                partner_id,
                product_id,
                rubro_id,
                qty_requested,
                qty_delivered,
                qty_invoiced,
                qty_pending,
                create_uid,
                create_date,
                write_uid,
                write_date
            )
            SELECT
                %s AS user_id,
                %s AS temporada,
                %s AS date_from,
                %s AS date_to,
                so.partner_id,
                sol.product_id,
                pt.categ_id AS rubro_id,

                SUM(COALESCE(sol.product_uom_qty, 0))
                    AS qty_requested,

                SUM(COALESCE(sol.qty_delivered, 0))
                    AS qty_delivered,

                SUM(COALESCE(sol.qty_invoiced, 0))
                    AS qty_invoiced,

                SUM(
                    GREATEST(
                        COALESCE(sol.product_uom_qty, 0)
                        - COALESCE(sol.qty_invoiced, 0),
                        0
                    )
                ) AS qty_pending,

                %s AS create_uid,
                NOW() AS create_date,
                %s AS write_uid,
                NOW() AS write_date

            FROM sale_order_line sol

            INNER JOIN sale_order so
                ON so.id = sol.order_id

            INNER JOIN product_product pp
                ON pp.id = sol.product_id

            INNER JOIN product_template pt
                ON pt.id = pp.product_tmpl_id

            WHERE so.partner_id = %s
            AND so.state IN ('sale', 'done')
            AND so.date_order::date BETWEEN %s AND %s
            AND sol.product_id IS NOT NULL
            AND sol.display_type IS NULL

            GROUP BY
                so.partner_id,
                sol.product_id,
                pt.categ_id

            ORDER BY
                sol.product_id
        """, (
            user_id,
            temporada,
            date_from,
            date_to,
            user_id,
            user_id,
            partner_id,
            date_from,
            date_to,
        ))

        # ---------------------------------------------------------
        # Relacionar pedidos de venta con cada producto
        # ---------------------------------------------------------

        cr.execute("""
            INSERT INTO report_product_sale_invoice_sale_order_rel (
                report_id,
                sale_id
            )
            SELECT DISTINCT
                report.id,
                so.id
            FROM report_product_sale_invoice report

            INNER JOIN sale_order so
                ON so.partner_id = report.partner_id

            INNER JOIN sale_order_line sol
                ON sol.order_id = so.id
            AND sol.product_id = report.product_id

            WHERE report.user_id = %s
            AND report.partner_id = %s
            AND report.temporada = %s
            AND so.state IN ('sale', 'done')
            AND so.date_order::date BETWEEN %s AND %s
            AND sol.display_type IS NULL

            ON CONFLICT DO NOTHING
        """, (
            user_id,
            partner_id,
            temporada,
            date_from,
            date_to,
        ))

        # ---------------------------------------------------------
        # Relacionar facturas vinculadas a las líneas de venta
        # ---------------------------------------------------------

        cr.execute("""
            INSERT INTO report_product_sale_invoice_account_move_rel (
                report_id,
                invoice_id
            )
            SELECT DISTINCT
                report.id,
                am.id
            FROM report_product_sale_invoice report

            INNER JOIN sale_order so
                ON so.partner_id = report.partner_id

            INNER JOIN sale_order_line sol
                ON sol.order_id = so.id
            AND sol.product_id = report.product_id

            INNER JOIN sale_order_line_invoice_rel invoice_rel
                ON invoice_rel.order_line_id = sol.id

            INNER JOIN account_move_line aml
                ON aml.id = invoice_rel.invoice_line_id

            INNER JOIN account_move am
                ON am.id = aml.move_id

            WHERE report.user_id = %s
            AND report.partner_id = %s
            AND report.temporada = %s
            AND so.state IN ('sale', 'done')
            AND so.date_order::date BETWEEN %s AND %s
            AND am.state = 'posted'
            AND am.move_type = 'out_invoice'

            ON CONFLICT DO NOTHING
        """, (
            user_id,
            partner_id,
            temporada,
            date_from,
            date_to,
        ))

        self.invalidate_cache()

        return True