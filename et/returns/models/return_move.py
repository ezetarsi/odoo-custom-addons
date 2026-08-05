from odoo import models, fields, api, _
from odoo.http import request, content_disposition
from odoo.exceptions import UserError, ValidationError
from collections import defaultdict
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
    partner_id = fields.Many2one('res.partner', string="Cliente que devuelve", domain=[('customer_rank', '>', 0)])
    devolution_partner_id = fields.Many2one('res.partner', string="Destinatario de la NC", domain=[('customer_rank', '>', 0)])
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
    invoice_partner_ids = fields.Many2many(
        'account.move',
        string="Facturas informadas por el cliente",
        domain="[('partner_id', '=', partner_id), ('move_type', '=', 'out_invoice'), ('state', '=', 'posted')]",
    )    

    company_force = fields.Many2one('res.company', string="Compañía Forzada", 
                                help="Si se selecciona, se forzará la compañía de la devolución a esta compañía, ignorando la compañía del cliente.")
    


    #------------------------------------------------
    #   ONCHANGE, DEPENDS, COMPUTE
    #------------------------------------------------

    @api.depends('move_lines.price_subtotal')
    def _compute_price_total(self):
        for record in self:
            if record.move_lines:
                record.price_total = sum(record.move_lines.mapped('price_subtotal'))
            else:
                record.price_total = 0

    @api.onchange('invoice_partner_ids')
    def _onchange_invoice_partner_ids(self):
        for record in self:
            if record.move_lines:
                record.move_lines.update_prices()
                record.move_lines._compute_subtotal()
    
    @api.depends('credit_notes')
    def _compute_credit_count(self):
        for record in self:
            record.credit_count = len(record.credit_notes)


    @api.onchange('partner_id')
    def _onchange_partner_id(self):
        for record in self:
            record.devolution_partner_id = record.partner_id.id if record.partner_id else False
            record.invoice_partner_ids = [(5, 0, 0)] # Limpiar facturas seleccionadas
            if record.move_lines:
                record.move_lines.update_prices()
                record.move_lines._compute_subtotal()

    def get_document_name(self, next_number):
        name = f'DEV-{next_number}'
        return name
    
    def set_name(self):      
        next_number = self.env['ir.sequence'].sudo().next_by_code('DEV')        
        name = f'DEV-{next_number}'
        self.name = name
    
    #------------------------------------------------
    #  FUNCIONES, ACTION
    #------------------------------------------------

    def _is_production_b_company(self, company):
        return company and company.id == 1


    def _get_vat_taxes_only(self, taxes):
        """
        Devuelve impuestos que NO sean percepciones/retenciones/IIBB.
        En tu caso esto deja IVA y saca ARBA/AGIP/IIBB.
        """
        return taxes.filtered(lambda tax: not self._is_iibb_tax(tax))


    def _get_price_unit_for_company(self, inv_line, company):
        """
        Si la NC sale por Producción B:
            precio = neto con descuento + IVA
            sin percepciones
            sin impuestos en la línea

        Si no:
            mantiene precio y descuento original.
        """

        if company and self._is_production_b_company(company):
            currency = inv_line.move_id.currency_id
            partner = inv_line.move_id.partner_id
            product = inv_line.product_id

            # Precio neto unitario aplicando descuento original
            net_unit_price = inv_line.price_unit

            # Tomamos solo IVA, quitando percepciones/retenciones
            vat_taxes = self._get_vat_taxes_only(inv_line.tax_ids)

            if vat_taxes:
                tax_res = vat_taxes.compute_all(
                    net_unit_price,
                    currency=currency,
                    quantity=1.0,
                    product=product,
                    partner=partner,
                )
                price_unit = tax_res['total_included']
            else:
                price_unit = net_unit_price

            return {
                'price_unit': price_unit,
                'discount': inv_line.discount,
            }

        return {
            'price_unit': inv_line.price_unit,
            'discount': inv_line.discount,
        }


    def _get_invoice_lines_count(self, return_line):
        """
        Busca líneas de factura disponibles para devolver.

        Prioridad:
        1) Líneas cuya cantidad disponible sea exactamente igual a la cantidad devuelta.
        2) Entre esas, la factura más actual.
        3) Si no hay exacta, usa las facturas más actuales primero.

        Mantiene prioridad sobre facturas seleccionadas en invoice_partner_ids.
        """
        self.ensure_one()
        if not self.partner_id:
            raise UserError(_("Debe seleccionar un cliente."))

        if not return_line.product_id:
            raise UserError(_("Hay una línea de devolución sin producto."))

        qty_requested = return_line.quantity_total or 0.0
        if qty_requested <= 0:
            return self.env['account.move.line']

        product = return_line.product_id
        rounding = product.uom_id.rounding or 0.01
        account_move_line = self.env['account.move.line']
        if not product.default_code:
            raise UserError(_("El producto %s no tiene código.") % product.display_name)

        product_default_code = product.default_code
        #colocar 9adelante de product_default_code
        product_default_code_2 = '9' + product_default_code
        product_ids = self.env['product.product'].search([('default_code', 'in', [product_default_code, product_default_code_2])])
        base_domain = [
            ('move_id.partner_id', '=', self.partner_id.id),
            ('product_id', 'in', product_ids.ids),
            ('parent_state', '=', 'posted'),
            ('move_id.move_type', '=', 'out_invoice'),
            # Facturas normales o facturas sin tipo LATAM configurado
            '|',
            ('move_id.l10n_latam_document_type_id', '=', False),
            ('move_id.l10n_latam_document_type_id.internal_type', '=', 'invoice'),

            ('move_id.payment_state', '!=', 'reversed'),
            ('display_type', '=', False),
            ('quantity', '>', 0),
        ]

        selected_invoice_ids = self.invoice_partner_ids.ids
        candidate_lines = account_move_line
        if selected_invoice_ids:
            selected_lines = account_move_line.search(
                base_domain + [('move_id', 'in', selected_invoice_ids)]
            )
            candidate_lines |= selected_lines

        fallback_domain = list(base_domain)
        if selected_invoice_ids:
            fallback_domain.append(('move_id', 'not in', selected_invoice_ids))

        fallback_lines = account_move_line.search(fallback_domain)
        candidate_lines |= fallback_lines
        candidate_lines = candidate_lines.filtered(
            lambda l: float_compare(
                (l.quantity - l.qty_devolucion),
                0,
                precision_rounding=rounding
            ) > 0
        )

        def sort_key(line):
            available_qty = line.quantity - line.qty_devolucion
            exact_qty = float_compare(
                available_qty,
                qty_requested,
                precision_rounding=rounding
            ) == 0
            selected_priority = line.move_id.id in selected_invoice_ids if selected_invoice_ids else False
            invoice_date = line.move_id.invoice_date or line.move_id.date or fields.Date.from_string('1900-01-01')
            return (
                1 if selected_priority else 0,
                1 if exact_qty else 0,
                invoice_date,
                line.move_id.id,
                line.id,
            )
        return candidate_lines.sorted(key=sort_key, reverse=True)

    def _allocate_return_line(self, return_line, reserved_qty_by_invoice_line=None):
        self.ensure_one()

        if reserved_qty_by_invoice_line is None:
            reserved_qty_by_invoice_line = defaultdict(float)

        qty_needed = return_line.quantity_total or 0.0
        allocations = []
        # Si no hay cantidad válida, se ignora directamente
        if qty_needed <= 0:
            return allocations
        
        lines_invoices = self._get_invoice_lines_count(return_line)
        # Si no hay facturas candidatas, se ignora directamente
        if not lines_invoices:
            return allocations

        product = return_line.product_id
        rounding = product.uom_id.rounding or 0.01
        local_reserved = defaultdict(float)
        for invoice_line in lines_invoices:
            already_reserved = (
                reserved_qty_by_invoice_line[invoice_line.id]
                + local_reserved[invoice_line.id]
            )

            available_qty = invoice_line.quantity - invoice_line.qty_devolucion - already_reserved
            if float_compare(available_qty, 0, precision_rounding=rounding) <= 0:
                continue

            qty_to_take = min(qty_needed, available_qty)
            allocations.append({
                'return_line': return_line,
                'invoice_line': invoice_line,
                'qty': qty_to_take,
            })
            local_reserved[invoice_line.id] += qty_to_take
            qty_needed -= qty_to_take
            if float_compare(qty_needed, 0, precision_rounding=rounding) <= 0:
                break

        # Si no alcanzó para cubrir toda la línea, se ignora toda la línea
        if float_compare(qty_needed, 0, precision_rounding=rounding) > 0:
            return []

        # Recién acá confirmamos las reservas
        for invoice_line_id, qty in local_reserved.items():
            reserved_qty_by_invoice_line[invoice_line_id] += qty

        return allocations   
    
    
                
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

    def _get_credit_note_document_type(self, invoice_doc_code):
        # Factura A -> Nota de Crédito A
        # Factura Crédito MiPyME A -> Nota de Crédito Crédito MiPyME A
        document_map = {'1': '3', '201': '203'}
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
        
    def _create_cn_without_x2many(self, company, journal, source_invoices, document_type, allocations, tax_bucket):
        accountMove = self.env['account.move']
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

        base_invoice = source_invoices[0]
        invoice_names = ", ".join(source_invoices.mapped('name'))
        is_fce_refund = document_type and document_type.code in ('203', '208', '213')

        cn_vals = {
            'move_type': 'out_refund',
            'company_id': company.id,
            'journal_id': journal.id,
            'partner_id': base_invoice.partner_id.id,
            'partner_shipping_id': base_invoice.partner_shipping_id.id or base_invoice.partner_id.id,
            'currency_id': base_invoice.currency_id.id,
            'invoice_date': fields.Date.context_today(self),
            'invoice_date_due': fields.Date.context_today(self),
            'invoice_payment_term_id': base_invoice.invoice_payment_term_id.id or False,
            'l10n_latam_document_type_id': document_type.id if document_type else False,
            'fiscal_position_id': base_invoice.fiscal_position_id.id or False,
            'invoice_origin': invoice_names,
            'payment_reference': invoice_names,
            'ref': f"Devolución {self.name} - Facturas {invoice_names}",
            'reversed_entry_id': base_invoice.id,
            'return_move': self.id,
        }
        if is_fce_refund:
            cn_vals['afip_fce_es_anulacion'] = True

        cn = accountMove.with_company(company).with_context(clean_ctx).create(cn_vals)
        lines_cmds = []
        for allocation in allocations:
            inv_line    = allocation['invoice_line']
            qty         = allocation['qty']
            if qty <= 0:
                continue

            source_cmds     = [(0, 0, {
                'source_invoice_line_id': inv_line.id,
                'quantity': qty,
            })]
            
            line_tax_bucket = allocation.get('tax_bucket') or tax_bucket
            return_taxes = self._get_return_tax_ids(
                inv_line,
                line_tax_bucket,
                target_company=company,
            )

            price_vals = self._get_price_unit_for_company(
                inv_line,
                company,
            )            

            lines_cmds.append((0, 0, {
                'product_id': inv_line.product_id.id or False,
                'name': inv_line.name,
                'quantity': qty,
                'product_uom_id': inv_line.product_uom_id.id or inv_line.product_id.uom_id.id,
                'price_unit': price_vals['price_unit'],
                'discount': price_vals['discount'],
                'account_id': self._get_account_for_company(inv_line, company).id,
                'tax_ids': [(6, 0, return_taxes.ids)],
                # Trazabilidad real hacia la factura/línea origen
                'return_source_ids': source_cmds,
            }))

        if not lines_cmds:
            raise UserError(_(
                "No se generaron líneas para la nota de crédito de la compañía %s."
            ) % company.display_name)

        cn.write({'invoice_line_ids': lines_cmds, 'l10n_latam_document_type_id': document_type.id if document_type else False})
        cn._recompute_dynamic_lines(recompute_all_taxes=True)
        cn._compute_amount()
        return cn

    def _is_iibb_tax(self, tax):
        """
        Detecta impuestos de percepción/retención IIBB, AGIP o ARBA.
        Ajustá los textos según cómo se llamen tus impuestos reales.
        """
        tax_name = (tax.name or "").lower()
        group_name = (tax.tax_group_id.name or "").lower()

        text = "%s %s" % (tax_name, group_name)

        return (
            "iibb" in text
            or "agip" in text
            or "arba" in text
            or "percepcion" in text
            or "percepción" in text
        )
    
    def _get_account_for_company(self, inv_line, company):
        """
        Devuelve una cuenta contable válida para la compañía destino de la NC.

        Si la cuenta original pertenece a la misma compañía, la usa.
        Si no, intenta buscar una cuenta equivalente en la compañía destino.
        """

        Account = self.env['account.account'].with_company(company)
        original_account = inv_line.account_id

        # 1) Si la cuenta original sirve para esta compañía, usarla
        if original_account and (
            not original_account.company_id
            or original_account.company_id.id == company.id
        ):
            return original_account

        # 2) Buscar cuenta con el mismo código en la compañía destino
        if original_account and original_account.code:
            mapped_account = Account.search([
                ('code', '=', original_account.code),
                ('company_id', '=', company.id),
                ('deprecated', '=', False),
            ], limit=1)

            if mapped_account:
                return mapped_account

        # 3) Buscar cuenta de ingresos del producto en la compañía destino
        product = inv_line.product_id.with_company(company).with_context(
            force_company=company.id
        )

        account = product.property_account_income_id

        # 4) Si el producto no tiene, buscar cuenta de ingresos de la categoría
        if not account and product.categ_id:
            categ = product.categ_id.with_company(company).with_context(
                force_company=company.id
            )
            account = categ.property_account_income_categ_id

        if account and (
            not account.company_id
            or account.company_id.id == company.id
        ):
            return account

        raise UserError(_(
            "No encontré una cuenta de ingresos válida para el producto %(product)s "
            "en la compañía %(company)s."
        ) % {
            'product': inv_line.product_id.display_name,
            'company': company.display_name,
        })    
    
    def _get_return_tax_ids(self, inv_line, tax_bucket, target_company=False):
        # Si la NC sale por Producción B, no lleva impuestos.
        if target_company and self._is_production_b_company(target_company):
            return self.env['account.tax']

        # Si la factura origen era Producción B, tampoco lleva impuestos.
        if inv_line.move_id.company_id.id == 1:
            return self.env['account.tax']

        if tax_bucket == "current_iibb":
            taxes = inv_line.tax_ids
        else:
            taxes = inv_line.tax_ids.filtered(lambda tax: not self._is_iibb_tax(tax))

        if target_company:
            taxes = self._map_taxes_to_company(taxes, target_company)
        return taxes

    def _map_taxes_to_company(self, taxes, company):
        """
        Busca impuestos equivalentes en la compañía destino.
        Si no encuentra equivalente, lo ignora.
        """
        AccountTax = self.env['account.tax']
        result = AccountTax.browse()

        for tax in taxes:
            # Si el impuesto ya es de esa compañía, lo usamos
            if not tax.company_id or tax.company_id.id == company.id:
                result |= tax
                continue

            domain = [
                ('company_id', '=', company.id),
                ('type_tax_use', '=', tax.type_tax_use),
                ('amount_type', '=', tax.amount_type),
                ('amount', '=', tax.amount),
                ('active', '=', True),
            ]

            # Primero intento por nombre exacto
            mapped_tax = AccountTax.search(domain + [('name', '=', tax.name)], limit=1)

            # Si no encuentra, intento por grupo fiscal
            if not mapped_tax and tax.tax_group_id:
                mapped_tax = AccountTax.search(
                    domain + [('tax_group_id', '=', tax.tax_group_id.id)],
                    limit=1
                )

            if mapped_tax:
                result |= mapped_tax

        return result

    def _get_tax_bucket_label(self, tax_bucket):
        if tax_bucket == "current_iibb":
            return "Mes actual con AGIP/ARBA"
        return "Solo IVA"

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
    
        
    def _get_total_return_invoice_ids(self, allocations):
        """
        Devuelve el set de IDs de facturas que quedan completamente devueltas
        con este conjunto de allocations: todas sus líneas presentes, cubriendo
        exactamente la cantidad que quedaba disponible en cada línea (considerando
        devoluciones parciales previas vía qty_devolucion). Si falta alguna línea
        o queda remanente, la factura NO se considera devolución total.
        """
        qty_by_line = defaultdict(float)
        invoices_involved = set()
        for alloc in allocations:
            inv_line = alloc['invoice_line']
            qty_by_line[inv_line.id] += alloc['qty']
            invoices_involved.add(inv_line.move_id.id)

        total_return_ids = set()
        for invoice_id in invoices_involved:
            invoice = self.env['account.move'].browse(invoice_id)
            invoice_lines = invoice.invoice_line_ids.filtered(lambda l: not l.display_type)
            if not invoice_lines:
                continue

            rounding = invoice.currency_id.rounding or 0.01
            is_total = True
            for line in invoice_lines:
                allocated_qty = qty_by_line.get(line.id, 0.0)
                available_before = line.quantity - line.qty_devolucion
                # tiene que cubrir TODO lo que quedaba disponible en cada línea
                if float_compare(allocated_qty, available_before, precision_rounding=rounding) != 0:
                    is_total = False
                    break

            if is_total:
                total_return_ids.add(invoice_id)

        return total_return_ids


    def _get_allocation_tax_bucket(self, allocation, total_return_invoice_ids):
        """
        current_iibb:
            Solo si la factura es del mes actual, tiene AGIP/ARBA/IIBB,
            Y la NC es una devolución TOTAL de esa única factura
            (mismas líneas, mismas cantidades disponibles).

        iva_only:
            Cualquier otro caso: devolución parcial, o NC que mezcla
            más de una factura.
        """
        inv_line = allocation['invoice_line']
        invoice = inv_line.move_id

        invoice_date = invoice.invoice_date or invoice.date
        today = fields.Date.context_today(self)

        same_month = (
            invoice_date
            and invoice_date.year == today.year
            and invoice_date.month == today.month
        )

        has_iibb = any(self._is_iibb_tax(tax) for tax in inv_line.tax_ids)
        is_total_return = invoice.id in total_return_invoice_ids

        if same_month and has_iibb and is_total_return:
            return "current_iibb"

        return "iva_only"

    def action_create_credit_notes(self):
        accountMove = self.env['account.move']
        all_created_moves = accountMove.browse()

        for rm in self:
            if not rm.move_lines:
                raise UserError(_("La devolución no tiene líneas."))

            # 1) Calcular TODAS las allocations primero
            all_allocations = []
            reserved_qty_by_invoice_line = defaultdict(float)
            for line in rm.move_lines.filtered(lambda l: l.check_disponibility):
                allocations = rm._allocate_return_line(
                    line,
                    reserved_qty_by_invoice_line=reserved_qty_by_invoice_line,
                )
                for allocation in allocations:
                    invoice = allocation['invoice_line'].move_id
                    if invoice.move_type != 'out_invoice' or invoice.state != 'posted':
                        raise UserError(_(
                            "Factura inválida. Debe ser una factura de cliente posteada: %s"
                        ) % invoice.display_name)
                all_allocations.extend(allocations)

            if not all_allocations:
                continue

            # 2) Saber qué facturas quedan devueltas totalmente
            total_return_invoice_ids = rm._get_total_return_invoice_ids(all_allocations)

            # 3) Asignar tax_bucket y armar las claves de agrupación
            groups = defaultdict(list)
            for allocation in all_allocations:
                invoice = allocation['invoice_line'].move_id
                tax_bucket = rm._get_allocation_tax_bucket(allocation, total_return_invoice_ids)
                allocation['tax_bucket'] = tax_bucket

                invoice_doc_code = invoice.l10n_latam_document_type_id.code if invoice.l10n_latam_document_type_id else False

                if rm.company_force:
                    forced_company = rm.company_force
                    if rm._is_production_b_company(forced_company):
                        key = (forced_company.id, 'production_b', False)
                    else:
                        key = (forced_company.id, 'forced_company', invoice_doc_code)
                else:
                    if tax_bucket == "current_iibb":
                        # con percepciones nunca se mezcla: 1 NC por factura
                        key = (invoice.company_id.id, tax_bucket, invoice_doc_code, invoice.id)
                    else:
                        key = (invoice.company_id.id, tax_bucket, invoice_doc_code)

                groups[key].append(allocation)

            if not groups:
                continue

            created_moves = accountMove.browse()
            created_moves_ids = []

            for key, allocations in groups.items():
                company_id = key[0]
                company = self.env['res.company'].browse(company_id)

                source_invoices = accountMove.browse(list(set(
                    a['invoice_line'].move_id.id for a in allocations
                )))
                if not source_invoices:
                    continue

                if len(source_invoices.mapped('partner_id')) > 1:
                    raise UserError(_("No se pueden mezclar clientes distintos en una misma nota de crédito."))
                if len(source_invoices.mapped('currency_id')) > 1:
                    raise UserError(_("No se pueden mezclar monedas distintas en una misma nota de crédito."))

                journal = rm._get_credit_note_journal(company)
                if rm._is_production_b_company(company):
                    document_type = False
                    tax_bucket = False
                else:
                    if rm.company_force:
                        invoice_doc_code = key[2]
                        tax_bucket = False
                    else:
                        tax_bucket = key[1]
                        invoice_doc_code = key[2]
                    document_type = rm._get_credit_note_document_type(invoice_doc_code)

                cn = rm._create_cn_without_x2many(
                    company=company,
                    journal=journal,
                    source_invoices=source_invoices,
                    document_type=document_type,
                    allocations=allocations,
                    tax_bucket=tax_bucket,
                )
                created_moves_ids.append(cn.id)
                created_moves |= cn

            rm.credit_notes = [(6, 0, created_moves_ids)]
            rm.state = 'done'
            all_created_moves |= created_moves

        if all_created_moves:
            return self._action_open_credit_notes(all_created_moves)
        return True    
    
    
    
class ReturnMoveLine(models.Model):
    _name = 'return.move.line'

    name = fields.Char(string="Nombre", required=True, default="Remito de prueba")
    return_move = fields.Many2one('return.move', string="Devolución")
    product_id = fields.Many2one('product.product', string="Producto")
    quantity_healthy = fields.Integer(string="Cant. Sana")
    quantity_broken = fields.Integer(string="Cant. Rota")
    quantity_total = fields.Integer(string="Cant. Total", compute="_compute_quantity_total", store=True)
    qty_available_return = fields.Float(string="Cant. Disponible para Devolver", readonly=True, store=True)
    qty_missing_return = fields.Float(string="Cant. Faltante para Devolver", readonly=True, store=True)
    uxb = fields.Integer(string="UxB", store=True)
    bultos = fields.Float(string="Bultos", compute="_compute_bultos", store=True)
    price_unit = fields.Float(string="Precio Unitario", store=True)
    discount = fields.Float(string="Descuento", store=True)
    price_subtotal = fields.Float(string="Precio Subtotal", compute="_compute_subtotal", store=True)
    state = fields.Selection(string='State', selection=[('draft','Borrador'), ('confirmed','Confirmado'), ('done', 'Hecho')])
    company_id = fields.Many2one(string="Compañía", comodel_name="res.company")
    invoice_id = fields.Many2one(string="Factura Asociada", comodel_name="account.move")
    invoice_line_id = fields.Many2one(string="Línea de Factura Asociada", comodel_name="account.move.line")
    invoice_ids = fields.Many2many(string="Facturas Asociadas", comodel_name="account.move", store=True)
    invoice_line_ids = fields.Many2many(string="Líneas de Factura Asociadas", comodel_name="account.move.line", store=True)
    company_ids = fields.Many2many(string="Compañías Asociadas", comodel_name="res.company", store=True)
    check_disponibility = fields.Boolean(string="Check Disponibilidad", default=True, store=True)

    @api.model
    def create(self, vals):
        res = super().create(vals)

        for record in res:
            record.update_prices()
            record._compute_subtotal()
            #uxb
            record.uxb = record.get_product_uxb(record.product_id)
            record._compute_bultos()
        return res

    #------------------------------------------------
    # ONCHANGE, DEPENDS, COMPUTE
    #------------------------------------------------

    @api.onchange('product_id')
    def _onchange_product_id(self):
        for record in self:
            if record.product_id:
                if record.return_move and record.return_move.partner_id:
                    record.uxb = record.get_product_uxb(record.product_id)
                    record.update_prices()                
                    record._compute_subtotal()
                    record._compute_bultos()
                else:
                    raise UserError(_("Debe seleccionar un cliente en la devolución antes de elegir un producto."))
                
    @api.onchange('quantity_healthy', 'quantity_broken')
    def _onchange_quantity_return(self):
        for record in self:
            if record.return_move and record.return_move.partner_id:
                record.update_prices()
                record._compute_subtotal()
                record._compute_bultos()
            else:
                raise UserError(_("Debe seleccionar un cliente en la devolución antes de ingresar cantidades."))
            
    @api.depends('price_unit', 'quantity_total', 'discount', 'product_id', 'check_disponibility')
    def _compute_subtotal(self):
        for record in self:
            if not record.check_disponibility:
                record.price_subtotal = 0.0
                continue

            subtotal = record.price_unit * record.quantity_total
            record.price_subtotal = subtotal * (1 - (record.discount or 0.0) / 100.0)

    @api.depends('quantity_healthy', 'quantity_broken')
    def _compute_quantity_total(self):
        for record in self:
            record.quantity_total = record.quantity_healthy + record.quantity_broken
            
    @api.depends('quantity_total')
    def _compute_bultos(self):
        for record in self:
            if record.uxb != 0:
                record.bultos = record.quantity_total / record.uxb
            else:
                record.bultos = 0

    #------------------------------------------------
    # FUNCIONES
    #------------------------------------------------
    def update_prices(self):
        for record in self:
            record.price_unit = 0.0
            record.discount = 0.0
            record.company_id = False
            record.invoice_id = False
            record.invoice_line_id = False
            record.check_disponibility = False
            record.qty_available_return = 0.0
            record.qty_missing_return = 0.0
            record.invoice_ids = [(5, 0, 0)]
            record.invoice_line_ids = [(5, 0, 0)]
            record.company_ids = [(5, 0, 0)]
            if not record.product_id or not record.return_move or not record.return_move.partner_id:
                continue

            qty_requested = record.quantity_total or 0.0
            if qty_requested <= 0:
                continue

            product = record.product_id
            rounding = product.uom_id.rounding or 0.01
            qty_needed = qty_requested
            line_invoice = record.return_move._get_invoice_lines_count(record)
            if not line_invoice:
                record.qty_missing_return = qty_requested
                record.check_disponibility = False
                continue

            total_qty = 0.0
            total_amount = 0.0
            invoice_ids = set()
            invoice_line_ids = set()
            company_ids = set()
            for inv_line in line_invoice:
                available_qty = inv_line.quantity - inv_line.qty_devolucion
                if float_compare(available_qty, 0, precision_rounding=rounding) <= 0:
                    continue

                qty_to_take = min(qty_needed, available_qty)
                net_price = inv_line.price_unit * (1 - (inv_line.discount or 0.0) / 100.0)
                total_amount += qty_to_take * net_price
                total_qty += qty_to_take
                invoice_ids.add(inv_line.move_id.id)
                invoice_line_ids.add(inv_line.id)
                company_ids.add(inv_line.company_id.id)
                qty_needed -= qty_to_take
                if float_compare(qty_needed, 0, precision_rounding=rounding) <= 0:
                    break

            record.qty_available_return = total_qty
            record.qty_missing_return = max(qty_requested - total_qty, 0.0)
            if total_qty:
                record.price_unit = total_amount / total_qty
                record.discount = 0.0
                record.invoice_ids = [(6, 0, list(invoice_ids))]
                record.invoice_line_ids = [(6, 0, list(invoice_line_ids))]
                record.company_ids = [(6, 0, list(company_ids))]

            if float_compare(qty_needed, 0, precision_rounding=rounding) <= 0:
                record.check_disponibility = True
            else:
                record.check_disponibility = False
            
    def get_product_uxb(self, product_id):
        if product_id.packaging_ids:
            return product_id.packaging_ids[0].qty
        else:
            raise UserError(_("El producto %s no tiene definida una unidad de embalaje (UxB). Por favor, defínala para poder calcular los bultos.") % product_id.display_name)