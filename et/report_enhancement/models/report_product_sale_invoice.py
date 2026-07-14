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
    partner_shipping_ids = fields.Many2many('res.partner', 'report_product_sale_invoice_partner_shipping_rel', 'report_id', 'partner_shipping_id',
        string='Direcciones de Entrega', readonly=True)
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
    def generate_report(self, temporada, date_from, date_to, partner_id, partner_shipping_id=None):
        user_id = self.env.uid
        cr = self.env.cr
        # ============================================================
        # 1. Eliminar reporte anterior del usuario
        # ============================================================
        # Direcciones de entrega
        cr.execute("""
            DELETE FROM report_product_sale_invoice_partner_shipping_rel
            WHERE report_id IN (
                SELECT id
                FROM report_product_sale_invoice
                WHERE user_id = %s
            )
        """, (
            user_id,
        ))

        # Pedidos relacionados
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

        # Facturas relacionadas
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

        # Líneas principales
        cr.execute("""
            DELETE FROM report_product_sale_invoice
            WHERE user_id = %s
        """, (
            user_id,
        ))

        # ============================================================
        # 2. Condición opcional por dirección de entrega
        # ============================================================

        shipping_condition = ''
        shipping_params = []

        if partner_shipping_id:
            shipping_condition = """
                AND so.partner_shipping_id = %s
            """
            shipping_params.append(partner_shipping_id)

        # ============================================================
        # 3. Crear reporte consolidado por cliente y producto
        # ============================================================

        insert_report_query = """
            WITH RECURSIVE category_tree AS (
                SELECT
                    pc.id AS category_id,
                    pc.id AS current_category_id,
                    pc.parent_id,
                    0 AS category_level
                FROM product_category pc

                UNION ALL

                SELECT
                    category_tree.category_id,
                    parent.id AS current_category_id,
                    parent.parent_id,
                    category_tree.category_level + 1
                FROM category_tree

                INNER JOIN product_category parent
                    ON parent.id = category_tree.parent_id
            ),
            category_root AS (
                SELECT DISTINCT ON (category_id)
                    category_id,
                    current_category_id AS root_category_id
                FROM category_tree
                ORDER BY
                    category_id,
                    category_level DESC
            )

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
                category_root.root_category_id AS rubro_id,

                SUM(
                    COALESCE(sol.product_uom_qty, 0)
                ) AS qty_requested,

                SUM(
                    COALESCE(sol.wms_qty_delivered, 0)
                ) AS qty_delivered,

                SUM(
                    COALESCE(sol.wms_qty_invoiced, 0)
                ) AS qty_invoiced,

                SUM(
                    GREATEST(
                        COALESCE(sol.product_uom_qty, 0)
                        - COALESCE(sol.wms_qty_delivered, 0),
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

            LEFT JOIN category_root
                ON category_root.category_id = pt.categ_id

            WHERE so.partner_id = %s
            AND so.state IN ('sale', 'done')
            AND so.date_order::date BETWEEN %s AND %s
            AND sol.product_id IS NOT NULL
            AND sol.display_type IS NULL
            AND sol.is_compromised IS TRUE

            {shipping_condition}

            GROUP BY
                so.partner_id,
                sol.product_id,
                category_root.root_category_id

            ORDER BY
                sol.product_id
        """.format(
            shipping_condition=shipping_condition,
        )

        insert_report_params = [
            user_id,
            temporada,
            date_from,
            date_to,
            user_id,
            user_id,
            partner_id,
            date_from,
            date_to,
        ]

        insert_report_params.extend(shipping_params)

        cr.execute(
            insert_report_query,
            tuple(insert_report_params),
        )

        # ============================================================
        # 4. Registrar direcciones de entrega relacionadas
        # ============================================================

        insert_shipping_query = """
            INSERT INTO report_product_sale_invoice_partner_shipping_rel (
                report_id,
                partner_shipping_id
            )
            SELECT DISTINCT
                report.id,
                so.partner_shipping_id

            FROM report_product_sale_invoice report

            INNER JOIN sale_order so
                ON so.partner_id = report.partner_id

            INNER JOIN sale_order_line sol
                ON sol.order_id = so.id
            AND sol.product_id = report.product_id

            WHERE report.user_id = %s
            AND report.partner_id = %s
            AND report.temporada = %s
            AND report.date_from = %s
            AND report.date_to = %s

            AND so.state IN ('sale', 'done')
            AND so.date_order::date BETWEEN %s AND %s
            AND so.partner_shipping_id IS NOT NULL
            AND sol.display_type IS NULL

            {shipping_condition}

            ON CONFLICT DO NOTHING
        """.format(
            shipping_condition=shipping_condition,
        )

        insert_shipping_params = [
            user_id,
            partner_id,
            temporada,
            date_from,
            date_to,
            date_from,
            date_to,
        ]

        insert_shipping_params.extend(shipping_params)

        cr.execute(
            insert_shipping_query,
            tuple(insert_shipping_params),
        )

        # ============================================================
        # 5. Registrar pedidos de venta relacionados
        # ============================================================

        insert_sale_query = """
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
            AND report.date_from = %s
            AND report.date_to = %s

            AND so.state IN ('sale', 'done')
            AND so.date_order::date BETWEEN %s AND %s
            AND sol.display_type IS NULL

            {shipping_condition}

            ON CONFLICT DO NOTHING
        """.format(
            shipping_condition=shipping_condition,
        )

        insert_sale_params = [
            user_id,
            partner_id,
            temporada,
            date_from,
            date_to,
            date_from,
            date_to,
        ]

        insert_sale_params.extend(shipping_params)

        cr.execute(
            insert_sale_query,
            tuple(insert_sale_params),
        )

        # ============================================================
        # 6. Registrar facturas relacionadas
        # ============================================================

        insert_invoice_query = """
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
            AND report.date_from = %s
            AND report.date_to = %s

            AND so.state IN ('sale', 'done')
            AND so.date_order::date BETWEEN %s AND %s

            AND am.state = 'posted'
            AND am.move_type = 'out_invoice'

            {shipping_condition}

            ON CONFLICT DO NOTHING
        """.format(
            shipping_condition=shipping_condition,
        )

        insert_invoice_params = [
            user_id,
            partner_id,
            temporada,
            date_from,
            date_to,
            date_from,
            date_to,
        ]

        insert_invoice_params.extend(shipping_params)

        cr.execute(
            insert_invoice_query,
            tuple(insert_invoice_params),
        )

        self.invalidate_cache()

        return True