from odoo import models, fields, api, _
from odoo.http import request, content_disposition
from odoo.exceptions import UserError, ValidationError
from odoo.tools import defaultdict
from odoo.models import BaseModel
from odoo.exceptions import UserError
from odoo.tools.float_utils import float_compare, float_round
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from io import BytesIO
from itertools import groupby
from datetime import timedelta, datetime
import logging


_logger = logging.getLogger(__name__)


class ReturnMove(models.Model):
    _name = 'return.move'

    name = fields.Char(string="Nombre", required=True, default="/")
    partner_id = fields.Many2one('res.partner', string="Cliente")
    sale_id = fields.Many2one('sale.order', string="Pedido de Venta")
    cause = fields.Selection(string="Motivo", default=False, selection=[
        ('error', 'Producto Erróneo'),
        ('broken','Producto Roto'),
        ('no', 'No lo quiere'),
        ('expensive', 'Muy caro'),
        ('bad', 'No lo pudo vender')])
    info = fields.Text(string="Información adicional")
    date = fields.Date(string="Fecha de Recepción", default=fields.Date.today)
    state = fields.Selection(string="Estado", default='draft', selection=[
        ('draft','Borrador'), 
        ('pending', 'Pendiente'), 
        ('inprogress', 'En Proceso'), 
        ('confirmed', 'Confirmado'), 
        ('done', 'Completa')
    ])
    move_lines = fields.One2many('return.move.line', 'return_move', string="Devoluciones Sanas")
    price_total = fields.Float(string="Total", compute="_compute_price_total")
    company_id = fields.Many2one('res.company', string="Compañía")
    wms_code = fields.Char("Código WMS")


    credit_notes = fields.One2many(string="Notas de Crédito", comodel_name="account.move", inverse_name="return_move")
    credit_count = fields.Integer(string="Notas de Crédito", compute="_compute_credit_count")
    
    #TITO AGREGADO+
    check_invoice = fields.Boolean(string="¿Facturas informadas por el cliente?", default=False)
    invoice_ids = fields.Many2many(
        'account.move',
        string="Facturas informadas por el cliente",
        domain="[('partner_id', '=', partner_id), ('move_type', '=', 'out_invoice'), ('state', '=', 'posted')]",
    )    
    
    
    #----------------------------------------------------
    ##   ACCIONES
    #----------------------------------------------------
    
    def _get_candidate_invoice_lines(self, return_line):
        """
        Busca líneas de factura disponibles para devolver.

        Prioridad:
        1) Facturas seleccionadas arriba en invoice_ids.
        2) Otras facturas antiguas del mismo cliente/producto con saldo disponible.
        """
        self.ensure_one()

        if not self.partner_id:
            raise UserError(_("Debe seleccionar un cliente."))

        if not return_line.product_id:
            raise UserError(_("Hay una línea de devolución sin producto."))

        account_move_line = self.env['account.move.line']

        base_domain = [
            ('move_id.partner_id', '=', self.partner_id.id),
            ('product_id', '=', return_line.product_id.id),
            ('parent_state', '=', 'posted'),
            ('move_id.move_type', '=', 'out_invoice'),
            ('display_type', '=', False),
            ('quantity', '>', 0),
        ]

        selected_invoice_ids = self.invoice_ids.ids
        candidate_lines = account_move_line
        # 1) Primero las facturas que informó el cliente
        if selected_invoice_ids:
            selected_lines = account_move_line.search(
                base_domain + [('move_id', 'in', selected_invoice_ids)],
                order="date asc, move_id asc, id asc"
            )
            candidate_lines |= selected_lines

        # 2) Después otras facturas antiguas con saldo disponible
        fallback_domain = list(base_domain)
        if selected_invoice_ids:
            fallback_domain.append(('move_id', 'not in', selected_invoice_ids))

        fallback_lines = account_move_line.search(
            fallback_domain,
            order="date asc, move_id asc, id asc"
        )

        candidate_lines |= fallback_lines

        # Solo líneas con saldo real disponible
        return candidate_lines.filtered(
            lambda l: (l.quantity - l.qty_devolucion) > 0
        )
    
    
    def _allocate_return_line(self, return_line):
        """
        Reparte la cantidad devuelta entre líneas de factura disponibles.

        Devuelve una lista de dicts:
        [
            {
                'return_line': return_line,
                'invoice_line': invoice_line,
                'qty': cantidad_a_devolver,
            }
        ]
        """
        self.ensure_one()

        qty_needed = return_line.quantity_total

        if qty_needed <= 0:
            raise UserError(_(
                "La cantidad a devolver del producto %s debe ser mayor a cero."
            ) % return_line.product_id.display_name)

        candidates = self._get_candidate_invoice_lines(return_line)

        allocations = []
        original_qty_needed = qty_needed

        product = return_line.product_id
        rounding = product.uom_id.rounding or 0.01

        for invoice_line in candidates:
            available_qty = invoice_line.quantity - invoice_line.qty_devolucion

            if float_compare(available_qty, 0, precision_rounding=rounding) <= 0:
                continue

            qty_to_take = min(qty_needed, available_qty)

            allocations.append({
                'return_line': return_line,
                'invoice_line': invoice_line,
                'qty': qty_to_take,
            })

            qty_needed -= qty_to_take

            if float_compare(qty_needed, 0, precision_rounding=rounding) <= 0:
                break

        if float_compare(qty_needed, 0, precision_rounding=rounding) > 0:
            raise UserError(_(
                "No hay cantidad suficiente para devolver el producto %(product)s.\n\n"
                "Cantidad solicitada: %(requested)s\n"
                "Cantidad disponible para devolución: %(available)s\n"
                "Cantidad faltante: %(missing)s"
            ) % {
                'product': product.display_name,
                'requested': original_qty_needed,
                'available': original_qty_needed - qty_needed,
                'missing': qty_needed,
            })

        return allocations
    
    def action_create_credit_notes(self):
        AccountMove = self.env['account.move']

        for rm in self:
            if not rm.move_lines:
                raise UserError(_("La devolución no tiene líneas."))

            groups = defaultdict(list)
            for line in rm.move_lines:
                allocations = rm._allocate_return_line(line)

                for allocation in allocations:
                    invoice_line = allocation['invoice_line']
                    invoice = invoice_line.move_id

                    if invoice.move_type != 'out_invoice' or invoice.state != 'posted':
                        raise UserError(_(
                            "Factura inválida. Debe ser una factura de cliente posteada: %s"
                        ) % invoice.display_name)

                    key = (invoice.company_id.id, invoice.id)
                    groups[key].append(allocation)

            if not groups:
                raise UserError(_("No se encontraron facturas disponibles para generar la nota de crédito."))

            created_moves = AccountMove.browse()
            created_moves_ids = []

            for (company_id, invoice_id), allocations in groups.items():
                invoice = AccountMove.browse(invoice_id)
                company = invoice.company_id

                journal = rm._get_credit_note_journal(company)
                document_type = rm._get_credit_note_document_type(invoice)

                cn = rm._create_cn_without_x2many(
                    company=company,
                    journal=journal,
                    invoice=invoice,
                    document_type=document_type,
                    allocations=allocations,
                )

                created_moves_ids.append(cn.id)
                created_moves |= cn

            rm.credit_notes = [(6, 0, created_moves_ids)]
            rm.state = 'done'
            return rm._action_open_credit_notes(created_moves)
        
    def _get_credit_note_journal(self, company):
        if company.id == 1:
            journal_code = 'FCX'
        else:
            journal_code = '00010'

        journal = self.env['account.journal'].search([
            ('type', '=', 'sale'),
            ('company_id', '=', company.id),
            ('code', '=', journal_code),
        ], limit=1)

        if not journal:
            raise UserError(_(
                "No encontré un diario de ventas para la compañía %s."
            ) % company.display_name)

        return journal


    def _get_credit_note_document_type(self, invoice):
        invoice_doc_code = invoice.l10n_latam_document_type_id.code
        # Factura A -> Nota de Crédito A
        # Factura Crédito MiPyME A -> Nota de Crédito Crédito MiPyME A
        document_map = {
            '1': '3',
            '201': '203',
        }

        refund_doc_code = document_map.get(invoice_doc_code)

        if not refund_doc_code:
            return False

        document_type = self.env['l10n_latam.document.type'].search([
            ('code', '=', refund_doc_code),
        ], limit=1)

        if not document_type:
            raise UserError(_(
                "No encontré el tipo de documento para nota de crédito con código %s."
            ) % refund_doc_code)

        return document_type
        
    def _create_cn_without_x2many(self, company, journal, invoice, document_type, allocations):
        AccountMove = self.env['account.move']

        clean_ctx = dict(self.env.context)
        for k in list(clean_ctx.keys()):
            if k.startswith('default_'):
                clean_ctx.pop(k, None)

        clean_ctx.update({
            'default_move_type': 'out_refund',
            'check_move_validity': False,
            'skip_invoice_sync': True,
            'mail_create_nosubscribe': True,
            'tracking_disable': True,
        })

        cn_vals = {
            'move_type': 'out_refund',
            'company_id': invoice.company_id.id,
            'journal_id': journal.id,
            'partner_id': invoice.partner_id.id,
            'partner_shipping_id': invoice.partner_shipping_id.id or invoice.partner_id.id,
            'currency_id': invoice.currency_id.id,
            'invoice_date': fields.Date.context_today(self),
            'invoice_date_due': fields.Date.context_today(self),
            'invoice_payment_term_id': invoice.invoice_payment_term_id.id or False,
            'fiscal_position_id': invoice.fiscal_position_id.id or False,
            'invoice_origin': invoice.invoice_origin or invoice.name,
            'payment_reference': invoice.payment_reference or invoice.name,
            'ref': f"Devolución {self.name} - Factura {invoice.name}",
            'reversed_entry_id': invoice.id,
            'return_move': self.id,
        }

        if document_type:
            cn_vals['l10n_latam_document_type_id'] = document_type.id

        cn = AccountMove.with_company(company).with_context(clean_ctx).create(cn_vals)

        lines_cmds = []

        for allocation in allocations:
            inv_line = allocation['invoice_line']
            qty = allocation['qty']

            if qty <= 0:
                continue

            lines_cmds.append((0, 0, {
                'product_id': inv_line.product_id.id or False,
                'name': "%s - Dev. factura %s" % (
                    inv_line.name or inv_line.product_id.display_name,
                    invoice.name,
                ),
                'quantity': qty,
                'product_uom_id': inv_line.product_uom_id.id or inv_line.product_id.uom_id.id,
                'price_unit': inv_line.price_unit or 0.0,
                'discount': inv_line.discount or 0.0,
                'account_id': inv_line.account_id.id,
                'tax_ids': [(6, 0, inv_line.tax_ids.ids or [])],

                # Este es el vínculo clave
                'return_source_invoice_line_id': inv_line.id,
            }))

        if not lines_cmds:
            raise UserError(_(
                "No se generaron líneas para la nota de crédito de la factura %s."
            ) % invoice.display_name)

        cn.write({'invoice_line_ids': lines_cmds})

        cn._recompute_dynamic_lines(recompute_all_taxes=True)
        cn._compute_amount()

        return cn
    #------------------------------------------------


    def set_name(self):      
        next_number = self.env['ir.sequence'].sudo().next_by_code('DEV')        
        name = f'DEV-{next_number}'
        self.name = name

    def action_confirm(self):
        for record in self:
            record.set_name()
            record.state = 'confirmed'

    def action_draft(self):
        for record in self:
            record.state = 'draft'



    def _action_open_credit_notes(self, credit_notes):
        action = self.env.ref('account.action_move_out_refund_type').read()[0]
        action['domain'] = [('id', 'in', credit_notes.ids)]
        if len(credit_notes) == 1:
            action['views'] = [(self.env.ref('account.view_move_form').id, 'form')]
            action['res_id'] = credit_notes.id
        return action
    
    def action_open_credit_notes(self):
        self.ensure_one()
        action = self.env.ref('account.action_move_out_refund_type').read()[0]
        action['domain'] = [('id', 'in', self.credit_notes.ids)]
        if len(self.credit_notes) == 1:
            action['views'] = [(self.env.ref('account.view_move_form').id, 'form')]
            action['res_id'] = self.credit_notes.id
        return action
    


    ### COMPUTED ###

    @api.depends('move_lines.price_subtotal')
    def _compute_price_total(self):
        for record in self:
            if record.move_lines:
                record.price_total = sum(record.move_lines.mapped('price_subtotal'))
            else:
                record.price_total = 0


    #@api.depends('credit_notes')
    #def _compute_credit_count(self):
    #    for record in self:
    #        record.credit_count = len(record.credit_notes)


    @api.onchange('partner_id')
    def _onchange_partner_id(self):
        for record in self:
            if record.move_lines:
                record.move_lines.update_prices()


    def get_document_name(self, next_number):
        
        name = f'DEV-{next_number}'

        return name



    # def action_create_credit_notes(self):
    #     AccountMove = self.env['account.move']

        
    #     for rm in self:
    #         rm.state = 'done'
    #         if not rm.move_lines:
    #             raise UserError(_("La devolución no tiene líneas."))

    #         groups = defaultdict(list)

    #         for line in rm.move_lines:               
    #             if not line.invoice_line_id or not line.invoice_id:
    #                 line.update_prices()

    #             if not line.invoice_line_id or not line.invoice_id:
    #                 continue

    #             if line.quantity_total == 0:
    #                 continue

    #             inv = line.invoice_id
    #             if inv.move_type != 'out_invoice' or inv.state != 'posted':
    #                 raise UserError(_("Factura inválida (debe ser factura cliente posteada): %s") % inv.display_name)

    #             company_id = inv.company_id.id
    #             groups[(company_id, inv.id)].append(line)

    #         created_moves = AccountMove
    #         created_moves_ids = []

    #         for (company_id, invoice_id), return_lines in groups.items():
    #             invoice = AccountMove.browse(invoice_id)
    #             company = invoice.company_id

    #             if company.id == 1:
    #                 journal = self.env['account.journal'].search([
    #                     ('type', '=', 'sale'),
    #                     ('company_id', '=', company.id),
    #                     ('code', '=', 'FCX')
    #                 ], limit=1)
    #             else:
    #                 journal = self.env['account.journal'].search([
    #                     ('type', '=', 'sale'),
    #                     ('company_id', '=', company.id),
    #                     ('code', '=', '00010')
    #                 ], limit=1)
    #             if not journal:
    #                 raise UserError(_("No encontré un diario de Ventas para la compañía %s") % company.display_name)


    #             if invoice.l10n_latam_document_type_id.code == '1':
    #                 document_type = self.env['l10n_latam.document.type'].browse(3)
    #             elif invoice.l10n_latam_document_type_id.code == '201':
    #                 document_type = self.env['l10n_latam.document.type'].browse(111)
    #             else:
    #                 document_type = False

    #             cn = rm._create_cn_without_x2many(company, journal, invoice, document_type, return_lines)
    #             created_moves_ids.append(cn.id)
    #             created_moves |= cn

    #         rm.credit_notes = [(6, 0, created_moves_ids)]

    #         for move in created_moves:
    #             if move.reversed_entry_id.l10n_latam_document_type_id.code == '201':
    #                 document_type = self.env['l10n_latam.document.type'].browse(111)
    #                 move.afip_fce_es_anulacion = True
    #                 move.l10n_latam_document_type_id = document_type.id
            
    #         return rm._action_open_credit_notes(created_moves)


    # def _create_cn_without_x2many(self, company, journal, invoice, document_type, return_lines):
    #     AccountMove = self.env['account.move']

    #     clean_ctx = dict(self.env.context)
    #     for k in list(clean_ctx.keys()):
    #         if k.startswith('default_'):
    #             clean_ctx.pop(k, None)

    #     clean_ctx.update({
    #         'default_move_type': 'out_refund',
    #         'check_move_validity': False,
    #         'skip_invoice_sync': True,
    #         'mail_create_nosubscribe': True,
    #         'tracking_disable': True,
    #     })

    #     cn_vals = {
    #         'move_type': 'out_refund',
    #         'company_id': invoice.company_id.id,
    #         'journal_id': journal.id,
    #         'partner_id': invoice.partner_id.id,
    #         'partner_shipping_id': invoice.partner_shipping_id.id or invoice.partner_id.id,
    #         'currency_id': invoice.currency_id.id,
    #         'invoice_date': fields.Date.context_today(self),
    #         'invoice_date_due': fields.Date.context_today(self),
    #         'invoice_payment_term_id': invoice.invoice_payment_term_id.id or False,
    #         'fiscal_position_id': invoice.fiscal_position_id.id or False,

    #         'invoice_origin': invoice.invoice_origin or invoice.name,
    #         'payment_reference': invoice.payment_reference or invoice.name,
    #         'ref': f"Devolución {self.name} - Factura {invoice.name}",
    #         'reversed_entry_id': invoice.id,
    #     }
       
    #     cn_vals.pop('line_ids', None)

    #     cn = AccountMove.with_company(company).with_context(clean_ctx).create(cn_vals)

    #     lines_cmds = []
    #     for rline in return_lines:
    #         inv_line = rline.invoice_line_id
    #         qty = rline.quantity_total
    #         if not qty or qty <= 0:
    #             continue

    #         lines_cmds.append((0, 0, {
    #             'product_id': inv_line.product_id.id or False,
    #             'name': inv_line.name or inv_line.product_id.display_name,
    #             'quantity': qty,
    #             'product_uom_id': (inv_line.product_uom_id.id or inv_line.product_id.uom_id.id),
    #             'price_unit': inv_line.price_unit or 0.0,
    #             'discount': inv_line.discount or 0.0,
    #             'account_id': inv_line.account_id.id,
    #             'tax_ids': [(6, 0, inv_line.tax_ids.ids or [])],
    #         }))

    #     cn.write({'invoice_line_ids': lines_cmds})
    #     cn._recompute_dynamic_lines(recompute_all_taxes=True)
    #     cn._compute_amount()
    #     return cn

class ReturnMoveLine(models.Model):
    _name = 'return.move.line'

    name = fields.Char(string="Nombre", required=True, default="Remito de prueba")
    return_move = fields.Many2one('return.move', string="Devolución")
    product_id = fields.Many2one('product.product', string="Producto")
    quantity_healthy = fields.Integer(string="Cantidad Sana")
    quantity_broken = fields.Integer(string="Cantidad Rota")
    quantity_total = fields.Integer(string="Total", compute="_compute_quantity_total")
    uxb = fields.Integer(string="UxB")
    bultos = fields.Float(string="Bultos", compute="_compute_bultos")
    price_unit = fields.Float(string="Precio Unitario")
    discount = fields.Float(string="Descuento")
    price_subtotal = fields.Float(string="Precio Subtotal", compute="_compute_subtotal")
    state = fields.Selection(string='State', selection=[('draft','Borrador'), ('confirmed','Confirmado'), ('done', 'Hecho')])
    company_id = fields.Many2one(string="Compañía", comodel_name="res.company")

    invoice_id = fields.Many2one(string="Factura Asociada", comodel_name="account.move")
    invoice_line_id = fields.Many2one(string="Línea de Factura Asociada", comodel_name="account.move.line")
    
    invoice_ids = fields.Many2many(string="Facturas Asociadas", comodel_name="account.move")
    invoice_line_ids = fields.Many2many(string="Líneas de Factura Asociadas", comodel_name="account.move.line")

    @api.model
    def create(self, vals):
        res = super().create(vals)

        for record in res:
            record.update_prices()
            record._compute_subtotal()
            record._onchange_product_uxb()
            record._compute_bultos()

        return res


    @api.onchange('product_id')
    def _onchange_product_id(self):
        for record in self:
            if record.product_id:
                record.update_prices()                
                record._compute_subtotal()
                record._onchange_product_uxb()
                record._compute_bultos()

    @api.onchange('product_id')
    def _onchange_product_uxb(self):
        for record in self:
            if record.product_id:
                record.uxb = record.get_product_uxb(record.product_id)


    @api.depends('quantity_healthy', 'quantity_broken')
    def _compute_quantity_total(self):
        for record in self:
            record.quantity_total = record.quantity_healthy + record.quantity_broken

    
    @api.depends('price_unit', 'quantity_total', 'discount', 'product_id')
    def _compute_subtotal(self):
        for record in self:
            subtotal = record.price_unit * record.quantity_total
            record.price_subtotal = subtotal * (1 - (record.discount or 0.0) / 100)


    def update_prices(self):
        for record in self:
            if record.product_id:
                record.invoice_line_id = record.get_last_invoice_line()

                if record.invoice_line_id:
                    record.invoice_id = record.invoice_line_id.move_id.id
                    record.price_unit = record.invoice_line_id.price_unit
                    record.discount = record.invoice_line_id.discount                
                    record.company_id = record.invoice_line_id.company_id.id


    def get_last_invoice_line(self):
        for record in self:
            last_invoice_line = self.env['account.move.line'].search([
                ('partner_id', '=', record.return_move.partner_id.id),
                ('product_id', '=', record.product_id.id),
                ('parent_state', '=', 'posted'),                
                ('move_id.move_type', '=', 'out_invoice'),
                ('display_type', '=', False),
            ], order="date desc, move_id desc, id desc", limit=1)

            if last_invoice_line:
                return last_invoice_line
            

    def get_product_uxb(self, product_id):
        if product_id.packaging_ids:
            return product_id.packaging_ids[0].qty
        

    @api.depends('quantity_total')
    def _compute_bultos(self):
        for record in self:
            if record.uxb != 0:
                record.bultos = record.quantity_total / record.uxb
            else:
                record.bultos = 0
