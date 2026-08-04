# -*- coding: utf-8 -*-
from odoo import models, api, fields, _
from collections import OrderedDict
from dateutil.relativedelta import relativedelta
from odoo.exceptions import AccessError, UserError, ValidationError
import logging, json, traceback
from datetime import date, datetime, timedelta
from odoo.tools.misc import format_date, format_amount, formatLang
from odoo.tools.float_utils import float_round, float_is_zero
import base64
import pprint
import uuid
import unicodedata
import socket
try:
    import requests.exceptions as requests_exceptions
except ImportError:
    requests_exceptions = None

_logger = logging.getLogger(__name__)

class AccountMoveInherit(models.Model):
    _inherit = "account.move"

    #transfer_id = fields.Many2one(string="Transferencia", comodel_name="wms.transfer")
    return_move = fields.Many2one(string="Devolución", comodel_name="return.move")
    wms_code = fields.Char(string="Código WMS")
    executive_id = fields.Many2one(
        'res.users',
        string="Ejecutivo de Cuenta",
        related='partner_id.executive_id',
        store=True,
        readonly=True
    )
    picking_ids = fields.Many2many(
        'stock.picking',
        'stock_picking_invoice_rel',
        'invoice_id',
        'picking_id',
        string='Remitos relacionados'
    )
    date_paid = fields.Date(string="Fecha de pago", tracking=True)
    amount_total_day = fields.Float(string="Total del día", compute="_compute_amount_total_day")
    payment_refs_html = fields.Html(string="Ref de Pagos", compute="_compute_payment_html", sanitize=True)
    payment_amount_html = fields.Html(string="Montos de Cobro", compute="_compute_payment_html", sanitize=True)
    payment_date_html = fields.Html(string="Fecha de Pagos", compute="_compute_payment_html", sanitize=True)
    payment_refs_html_rp = fields.Html(string="Ref de Pagos", compute="_compute_payment_html_rp", sanitize=True)
    payment_amount_html_rp = fields.Html(string="Montos de Cobro", compute="_compute_payment_html_rp", sanitize=True)
    calendar_color_state = fields.Selection([
        ('paid', 'Pagado'),
        ('not_paid', 'No Pagado'),
    ], compute='_compute_calendar_color_state', store=False)
    total_amount_paid = fields.Float(string="Monto Pagado", compute="_compute_total_amount_paid")
    category_ids = fields.Many2many('product.category', string="Categoría", compute="_compute_category_ids")
    pricelist_id = fields.Many2one('product.pricelist', string="Lista de Precios")
    special_price = fields.Boolean(string="Precio Especial", default=False)
    #Diferencia entre debit - credit 
    balance_diff = fields.Float(string="Diferencia Debe - Haber", compute="_compute_balance_diff")
    fiscal_period_config_id = fields.Many2one("account.fiscal.period.config", string="Ejercicio de Cierre/Apertura", copy=False, readonly=True)
    #bloqueo de contabilidad para evitar modificaciones en líneas de asiento relacionadas a los movimientos de cierre y apertura generados por el módulo
    period_cut_locked = fields.Boolean(string="Período de Corte Bloqueado", store=True, tracking=True, copy=False)
    #Pago Automatico Configuracion por Factura Proveedor
    payment_automatic_bool = fields.Boolean(string="Pago Automático", store=True, readonly=True)
    daily_to_pay = fields.Many2one('account.journal', string='Diario de Pago', domain="[('company_id', '=', company_id)]",
                                    help='Seleccionar el diario para los pagos automáticos a proveedores de AFIP.')
    method_to_pay = fields.Selection(string='Método de Pago', selection=[('cash', 'Efectivo')], 
                                    help='Seleccionar el método de pago para los pagos automáticos a proveedores de AFIP.', default='cash')
    invoice_payment_term_id = fields.Many2one('account.payment.term', string='Plazos de pago', check_company=True, 
                                            tracking=True, domain="['|', ('company_id', '=', False), ('company_id', '=', company_id)]")
    amount_percepcion = fields.Monetary(
        string='Imp. Percepciones',
        compute='_compute_tax_split_amounts',
        store=False,
        currency_field='currency_id',
    )

    amount_iva = fields.Monetary(
        string='Imp. IVA',
        compute='_compute_tax_split_amounts',
        store=False,
        currency_field='currency_id',
    )
    tna_porcent = fields.Float(string="Tasa (TNA)", store=True, copy=False, tracking=True,
                            help="Tasa Nominal Anual (TNA) expresada en porcentaje, utilizada para calcular los intereses de la factura.")
    imp_sello = fields.Float(string="Imp. Sello", store=True, copy=False, readonly=True,
                            help="Impuesto de Sello expresado en porcentaje, utilizado para calcular los intereses de la factura.")
    is_payment_settlement = fields.Boolean(string="Liquidación de Pago", store=True, copy=False, readonly=True, 
                                        default=True, help="Indica si la factura es una liquidación de pago generada a partir de un archivo de liquidación de pagos.")

    @api.depends(
        'line_ids.tax_line_id',
        'line_ids.amount_currency',
        'line_ids.balance',
        'line_ids.display_type',
        'move_type',
    )
    def _compute_tax_split_amounts(self):
        for move in self:
            amount_percepcion = 0.0
            amount_iva = 0.0

            tax_lines = move.line_ids.filtered(lambda l: l.tax_line_id)

            for line in tax_lines:
                tax = line.tax_line_id

                line_amount = abs(line.amount_currency or line.balance)

                tax_name = (tax.name or '').upper()
                tax_desc = (tax.description or '').upper()
                group_name = (tax.tax_group_id.name or '').upper() if tax.tax_group_id else ''

                text = '%s %s %s' % (tax_name, tax_desc, group_name)

                is_iva = 'IVA' in text

                is_percepcion = (
                    tax.amount_type == 'partner_tax'
                    or 'PERCEPC' in text
                    or 'PERCEPCION' in text
                    or 'PERCEPCIÓN' in text
                    or 'IIBB' in text
                    or 'ARBA' in text
                    or 'AGIP' in text
                )

                if is_percepcion:
                    amount_percepcion += line_amount
                elif is_iva:
                    amount_iva += line_amount

            move.amount_percepcion = amount_percepcion
            move.amount_iva = amount_iva

    # ENVIO DE CORREO---------------------------------------------------------
    def _get_default_invoice_mail_template(self):
        """Toma una plantilla estándar si existe; si no, buscá una de account.move."""
        self.ensure_one()

        # En muchas BD existe este XMLID (si no, cae al search)
        template = self.env.ref("account.email_template_edi_invoice", raise_if_not_found=False)
        if template:
            return template

        # Alternativa: buscar cualquier template de account.move
        template = self.env["mail.template"].search(
            [("model_id.model", "=", "account.move")],
            limit=1
        )
        if not template:
            raise UserError(_("No hay plantilla de email configurada para Facturas (mail.template)."))
        return template


    def _get_or_create_invoice_pdf_attachment(self, pdf_bytes, filename):
        self.ensure_one()
        Attachment = self.env["ir.attachment"].sudo()

        # Evitar duplicados: si ya existe el mismo nombre para esta factura, reutilizar
        existing = Attachment.search([
            ("res_model", "=", "account.move"),
            ("res_id", "=", self.id),
            ("name", "=", filename),
            ("mimetype", "=", "application/pdf"),
        ], limit=1)

        if existing:
            return existing

        return Attachment.create({
            "name": filename,
            "type": "binary",
            "datas": base64.b64encode(pdf_bytes),
            "mimetype": "application/pdf",
            "res_model": "account.move",
            "res_id": self.id,
        })
        
    #metodo de balance diff
    @api.depends('line_ids.debit', 'line_ids.credit', 'move_type')
    def _compute_balance_diff(self):
        for record in self:
            if record.move_type == 'entry' and record.line_ids:
                total_debit = sum(record.line_ids.mapped("debit"))
                total_credit = sum(record.line_ids.mapped("credit"))
                diff = total_debit - total_credit
                rounding = record.company_id.currency_id.rounding
                diff = float_round(diff, precision_rounding=rounding)
                # evitar -0.00
                if float_is_zero(diff, precision_rounding=rounding):
                    diff = 0.00
                record.balance_diff = diff
            else:
                record.balance_diff = 0.00
   
    def action_mail_invoice_partner_send(self):
        """
        Envío DIRECTO (sin modal):
        - Renderiza PDF
        - Guarda adjunto en la factura
        - Envía email con plantilla + adjunto
        - Marca invoice_sent
        - Log en chatter
        """
        for move in self:
            if move.move_type not in ("out_invoice", "out_refund"):
                continue
            if not move.partner_id.email:
                raise ValidationError(_("El cliente '%s' no tiene un Correo configurado.") % move.partner_id.display_name)
            base_url = self.env["ir.config_parameter"].sudo().get_param("web.base.url")
            template = self.env.ref("account_enhancement.mail_template_invoice_facture_client").with_context(base_url=base_url)
            report = self.env.ref("account.account_invoices_without_payment")  # ir.actions.report
            pdf_bytes, render = report._render_qweb_pdf([move.id])
            filename = "%s.pdf" % ((move.name or "Factura").replace("/", "_"))
            attachment = move._get_or_create_invoice_pdf_attachment(pdf_bytes, filename)

            email_values_cliente = {
                "email_from": f"Sebigus <{move.company_id.email}>",
                "email_to": move.partner_id.email,
                "subject":  f"{move.company_id.name.upper()}-FACTURA: {move.name}" if move.company_id.id != 1 else f"SEBIGUS-COTIZACION: {move.name}",
                "attachment_ids": [(4, attachment.id)],
            }
            email_values_user = {
                "email_from": f"Sebigus <{move.company_id.email}>",
                "email_to": move.invoice_user_id.partner_id.email,
                "subject":  f"{move.company_id.name.upper()}-FACTURA: {move.name}" if move.company_id.id != 1 else f"SEBIGUS-COTIZACION: {move.name}",
                "attachment_ids": [(4, attachment.id)],
            }

            # Enviar tanto al cliente como al usuario asignado
            for email_values in [email_values_cliente, email_values_user]:
                if not email_values["email_to"]:
                    continue  # saltar si no hay email
                template.with_context(
                    lang=move.partner_id.lang or self.env.user.lang,
                    force_email=True,
                ).send_mail(
                    move.id,
                    force_send=True,
                    raise_exception=True,
                    email_values=email_values,
                )

            # Registrar en chatter y dejar el adjunto visible en la factura
            move.message_post(
                body="Factura enviada por correo a %s" % (move.partner_id.email or "N/A"), attachment_ids=[attachment.id])
        return
    
    
    #---------------------------
    # Acciones de desbloqueo
    #---------------------------
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            rec = self.new(vals)
            if rec.period_cut_locked:
                raise ValidationError(_("No se puede crear un pedido con 'Período de Corte Bloqueado' activo."))
            if rec.date:
                rec._validate_account_blocked(
                    date_value=rec.date,
                    company_id=rec.company_id.id,
                )
            # Agregar el comercial correspondiente al cliente, si no viene en vals
            if rec.partner_id and 'invoice_user_id' not in vals:
                vals['invoice_user_id'] = rec.partner_id.user_id.id
        return super().create(vals_list) 
    
    def write(self, vals):
        """
        Permite modificaciones técnicas para impresión y valida el período
        contable antes de modificar la factura.
        """
        if self.env.context.get('skip_cta_particular_normalize'):
            return super().write(vals)

        technical_fields_allowed = {'message_main_attachment_id'}
        if set(vals.keys()).issubset(technical_fields_allowed):
            return super().write(vals)

        for rec in self:
            period_cut_locked = vals.get('period_cut_locked', rec.period_cut_locked)
            if period_cut_locked:
                raise ValidationError(_(
                    "No se puede modificar un pedido con "
                    "'Período de Corte Bloqueado' activo."
                ))

            date = vals.get('date', rec.date)
            company_id = vals.get(
                'company_id',
                rec.company_id.id,
            )

            if date:
                rec._validate_account_blocked(
                    date_value=date,
                    company_id=company_id,
                )

        # Primero Odoo guarda y recalcula todas las líneas.
        return super().write(vals)
    
    def unlink(self):
        for rec in self:
            if rec.period_cut_locked:
                raise ValidationError(_("No se puede eliminar un movimiento con 'Período de Corte Bloqueado' activo."))
            if rec.date:
                rec._validate_account_blocked(
                    date_value=rec.date,
                    company_id=rec.company_id.id,
                )
            Return = rec.env['return.move']
            returns = Return.search([('credit_notes', 'in', rec.id)])
            if returns:
                cmds = [(3, rec.id)]
                returns.write({'credit_notes': cmds})
        return super().unlink()
    
    def _recompute_payment_terms_lines(self):
        res = super()._recompute_payment_terms_lines()
        self._cleanup_duplicate_custom_payable_lines()
        return res

    def _cleanup_duplicate_custom_payable_lines(self):
        for move in self:
            # Solo facturas y notas de crédito de proveedor
            if move.move_type not in ('in_invoice', 'in_refund'):
                continue
            if not move.partner_id:
                continue

            partner = move.partner_id.commercial_partner_id.with_company(move.company_id)
            payable_account = partner.property_account_payable_id
            if not payable_account or payable_account.user_type_id.type in ('receivable', 'payable'):
                continue  # Odoo la maneja bien solo

            special_lines = move.line_ids.filtered(lambda l: l.account_id == payable_account)
            if not special_lines:
                continue

            # 1) Dejar una sola línea en esa cuenta
            keep = special_lines[0]
            extra = special_lines - keep
            if extra:
                move.line_ids -= extra

            # 2) Recalcular su importe para que el asiento balancee
            other_lines = move.line_ids - keep
            balance_needed = -sum(other_lines.mapped('balance'))
            keep.update({
                'debit': balance_needed if balance_needed > 0 else 0.0,
                'credit': -balance_needed if balance_needed < 0 else 0.0,
            })
        
    def _validate_account_blocked(self, date_value, company_id):
        self.ensure_one()

        blocked_record = self.env['account.blocked'].search([
            ('company_id', '=', company_id),
            ('state', '=', 'blocked'),
            ('date_limit', '>=', fields.Date.to_date(date_value)),
        ], limit=1)

        if blocked_record:
            raise ValidationError(_(
                "No se puede crear, modificar o eliminar un movimiento con fecha dentro del período bloqueado. "
                "Por favor, revise la configuración de bloqueo de períodos contables."
            ))
    
    def validate_invoice_payment_term_id(self):
        for rec in self:
            if rec.move_type == 'out_invoice':
                if rec.l10n_latam_document_type_id.code in ['201', '206', '211'] and not rec.invoice_payment_term_id:
                    raise ValidationError(_("El plazo de pago de la factura es obligatorio para facturas electrónicas de cliente."))
    
    def action_lock_period_cut(self):
        self.ensure_one()
        sql = """
            UPDATE account_move
            SET period_cut_locked = TRUE
            WHERE id = %s
        """
        self.env.cr.execute(sql, (self.id,))

    def action_unlock_period_cut(self):
        self.ensure_one()
        sql = """
            UPDATE account_move
            SET period_cut_locked = FALSE
            WHERE id = %s
        """
        self.env.cr.execute(sql, (self.id,))
        
    def action_update_descount_sale_order(self):
        for move in self:
            if move.move_type == 'out_invoice' and move.invoice_origin:
                sale_order = self.env['sale.order'].search([('name', '=', move.invoice_origin)], limit=1)
                if sale_order:
                    for line in move.invoice_line_ids:
                        sale_line = sale_order.order_line.filtered(lambda l: l.product_id == line.product_id)
                        if sale_line:
                            sale_line.discount = line.discount
    
    def action_post(self):
        
        # for record in self:
        #     if record.company_id.id in (2, 3, 4):
        #         if record.move_type == 'out_invoice':
        #             if record.journal_id.afip_ws:
        #                 raise UserError('No se puede confirmar facturas en este momento.')

        #VALIDAR IMPUESTOS
        for move in self:
            #solo para NC y facturas de clientes
            if move.move_type in ['out_invoice', 'out_refund'] and move.partner_id:
                move.update_taxes()
            
        #VALIDAR
        for move in self:
            #VALIDAR FACTURAS DE CLIENTE:
            if move.move_type == 'out_invoice':
                move.validate_invoice_blocked()
            
            move.validate_invoice_payment_term_id()
            #validar nota de credito sea de tipo comprobante nota de credito
            if move.move_type == 'out_refund' and move.company_id != 1:
                if move.l10n_latam_document_type_id and move.l10n_latam_use_documents:
                    internal_type = move.l10n_latam_document_type_id.internal_type
                    if not internal_type:
                        internal_type = 'No esta definido'
                    if move.l10n_latam_document_type_id.internal_type != 'credit_note' and move.l10n_latam_use_documents:
                        raise ValidationError(_("Se esperaba una Nota de Crédito, pero el Tipo Comprobante es: %s.") % (
                            internal_type,
                        ))
        
        res = super().action_post()
        return res
    
    
    def _action_create_payment_group_automatic(self):
        """Crea un grupo de pagos para esta factura, si no existe ya uno relacionado."""
        self.ensure_one()
        # Solo para facturas de proveedor, crear payment_group y payment al validar la factura, si el proveedor tiene pago automático activo
        payment_group_vals = {
            'partner_id': self.partner_id.id,
            'payment_date': fields.Date.context_today(self),
            'to_pay_amount': self.amount_total,
            'partner_type': 'supplier',
            'currency_id': self.currency_id.id,
            'communication': f"Pago automático de factura {self.name}",
            'company_id': self.company_id.id,
            'to_pay_move_line_ids': [(4, line.id) for line in self.line_ids if line.account_id.internal_type in ('payable', 'liquidity')], # asociar líneas de factura al grupo de pago para conciliación automática
        }
        payment_group = self.env['account.payment.group'].create(payment_group_vals)
        payment_vals = {
            'payment_group_id': payment_group.id,
            'amount': self.amount_total,
            'currency_id': self.currency_id.id,
            'date': fields.Date.context_today(self),
            'partner_id': self.partner_id.id,
            'journal_id': self.partner_id.daily_to_pay.with_context(company_id=self.company_id.id).id,
            'payment_type': 'outbound',
        }
        self.env['account.payment'].create(payment_vals)
        payment_group.post()


    def action_inverse_debit_credit(self):
        for record in self:
            if record.state != 'draft':
                raise UserError('El asiento debe estar en borrador para realizar esta acción.')

            if record.move_type != 'entry':
                raise UserError('El asiento debe ser manual para realizar esta acción.')
            

            commands = []
            for line in record.line_ids:
                commands.append((1, line.id, {
                    'debit': line.credit,
                    'credit': line.debit,
                }))

            if commands:
                record.with_context(check_move_validity=False).write({
                    'line_ids': commands
                })

                record._check_balanced()

    @api.depends('line_ids.product_id')
    def _compute_category_ids(self):
        for record in self:
            if record.line_ids:
                categories = record.line_ids.mapped('product_id.categ_id.parent_id')
                categories_ids = categories.filtered(lambda c: c and c.id).ids
                record.category_ids = [(6, 0, categories_ids)]
            else:
                record.category_ids = [(5, 0, 0)]


    def _reverse_moves(self, default_values_list=None, cancel=False):
        reversed_moves = super()._reverse_moves(default_values_list=default_values_list, cancel=cancel)

        for new_move, origin in zip(reversed_moves, self):
            if origin.move_type in ('out_invoice', 'out_refund', 'out_receipt'):
                if 'invoice_user_id' in new_move._fields:
                    new_move.invoice_user_id = origin.invoice_user_id.id
                if 'team_id' in new_move._fields:
                    new_move.team_id = origin.team_id.id
        return reversed_moves
    

    @api.depends('invoice_payments_widget')
    def _compute_total_amount_paid(self):
        for move in self:
            move.total_amount_paid = 0.0
            data = move.invoice_payments_widget
            if not data:
                continue

            try:
                payload = json.loads(data)
            except Exception:
                payload = False

            if not isinstance(payload, dict):
                continue

            content = payload.get('content') or []
            if not content:
                continue

            for item in content:
                amt = float(item.get('amount') or 0.0)
                move.total_amount_paid += amt


    def _compute_calendar_color_state(self):
        for move in self:
            if move.payment_state == 'paid':
                move.calendar_color_state = 'paid'
            else:
                move.calendar_color_state = 'not_paid'


    @api.depends('invoice_payments_widget')
    def _compute_payment_html(self):
        # contenedor que permite varias líneas
        wrap_css = (
            "white-space: normal;"
            "display: flex;"
            "flex-wrap: wrap;"
            "gap: 4px;"
            "align-items: center;"
        )
        # estilo de cada “cuadrito”
        box_css = (
            "display: inline-block;"
            "padding: 2px 6px;"
            "border: 1px solid #dcdcdc;"
            "border-radius: 6px;"
            "background: #f7f7f7;"
            "font-size: 12px;"
            "line-height: 18px;"
        )

        for move in self:
            move.payment_refs_html = False
            move.payment_amount_html = False
            move.payment_date_html = False
            move.total_amount_paid = 0.0

            data = move.invoice_payments_widget
            if not data:
                continue

            try:
                payload = json.loads(data)
            except Exception:
                payload = False

            if not isinstance(payload, dict):
                continue

            content = payload.get('content') or []
            if not content:
                continue

            # Ordenar por fecha (opcional)
            try:
                content = sorted(content, key=lambda d: d.get('date') or '')
            except Exception:
                pass

            # Acumuladores y anti-duplicado
            refs_tags, amts_tags, dates_tags = [], [], []
            seen = set()

            for item in content:
                ref = item.get('ref') or ''
                amt = float(item.get('amount') or 0.0)
                dstr = item.get('date') or ''
                dval = fields.Date.from_string(dstr) if dstr else False

                # clave para evitar duplicados del mismo pago
                key = item.get('account_payment_id') or item.get('payment_id') or f"{ref}|{dstr}|{amt}"
                if key in seen:
                    continue
                seen.add(key)

                # formateos
                amount_txt = format_amount(self.env, amt, move.currency_id or self.env.company.currency_id)
                date_txt = format_date(self.env, dval) if dval else ''
                move.total_amount_paid += amt
                # tags
                if ref:
                    refs_tags.append(f"<span style='{box_css}'>{ref}</span>")
                amts_tags.append(f"<span style='{box_css}'>{amount_txt}</span>")
                dates_tags.append(f"<span style='{box_css}'>{date_txt}</span>")

            if refs_tags:
                move.payment_refs_html = f"<div style='{wrap_css}'>{''.join(refs_tags)}</div>"
            if amts_tags:
                move.payment_amount_html = f"<div style='{wrap_css}'>{''.join(amts_tags)}</div>"
            if dates_tags:
                move.payment_date_html = f"<div style='{wrap_css}'>{''.join(dates_tags)}</div>"

    @api.depends('invoice_payments_widget')
    def _compute_payment_html_rp(self):
        wrap_css = "white-space:normal;display:flex;flex-wrap:wrap;gap:4px;align-items:center;"
        box_css  = "display:inline-block;padding:2px 6px;border:1px solid #dcdcdc;border-radius:6px;background:#f7f7f7;font-size:12px;line-height:18px;"

        for move in self:
            move.payment_refs_html_rp = False
            move.payment_amount_html_rp = False
            move.total_amount_paid = 0.0

            data = move.invoice_payments_widget
            try:
                payload = json.loads(data) if data else None
            except Exception:
                payload = None
            if not isinstance(payload, dict):
                continue

            content = payload.get('content') or []
            # (opcional) ordenar por fecha para consistencia visual
            try:
                content = sorted(content, key=lambda d: d.get('date') or '')
            except Exception:
                pass

            # Agrupar por ref y sumar montos
            sums_by_ref = OrderedDict()
            for item in content:
                ref = (item.get('ref') or '').strip()
                if not ref:
                    # si querés incluir los sin ref, podés hacer: ref = _("Sin ref.")
                    continue
                amt = float(item.get('amount') or 0.0)
                sums_by_ref[ref] = sums_by_ref.get(ref, 0.0) + amt

            if not sums_by_ref:
                continue

            # total cobrado (sobre lo agregado)
            move.total_amount_paid = sum(sums_by_ref.values())

            cur = move.currency_id or self.env.company.currency_id
            ref_tags = []
            amt_tags = []
            for ref, total in sums_by_ref.items():
                ref_tags.append(f"<span style='{box_css}'>{ref}</span>")
                amt_tags.append(f"<span style='{box_css}'>{format_amount(self.env, total, cur)}</span>")

            move.payment_refs_html_rp = f"<div style='{wrap_css}'>{''.join(ref_tags)}</div>"
            move.payment_amount_html_rp = f"<div style='{wrap_css}'>{''.join(amt_tags)}</div>"

    def _compute_amount_total_day(self):
        for record in self:
            if record.date_paid:
                #debe sumar las facturas de la misma fecha y sumar el amount_residual
                invoices = self.search([
                    ('date_paid', '=', record.date_paid),
                    ('move_type', '=', 'in_invoice'),
                    ('payment_state', '!=', 'paid'),
                    ('state', '=', 'posted'),
                ])
                record.amount_total_day = sum(inv.amount_residual for inv in invoices)
            else:
                record.amount_total_day = 0

    @api.onchange('journal_id')
    def _onchange_journal_id(self):
        for record in self:
            if record.journal_id:
                if record.journal_id.code == '00011':
                    invoice_incoterm_id = self.env['account.incoterms'].search([('code', '=', 'FAS')], limit=1).id
                    record.invoice_incoterm_id = invoice_incoterm_id
            
    @api.onchange('l10n_latam_document_type_id')
    def _onchange_document_type(self):
            for record in self:
                if record.l10n_latam_document_type_id.code == '201':

                    res_partner_bank = self.env['res.partner.bank'].search([
                    ('bank_name', '=', 'Banco Industrial S.A.'),
                    ('company_id', '=', record.company_id.id)
                    ], limit=1)

                    if res_partner_bank:
                        record.partner_bank_id = res_partner_bank.id
                    else:
                        raise UserError('No se encontró banco destinatario, asignar manualmente')

    @api.onchange('partner_id')
    def _onchange_journal_gc(self):
        for record in self:
            if record.partner_id:
                #solo para NC y facturas de clientes
                if record.move_type in ['out_invoice', 'out_refund'] and record.partner_id:
                    #actualizar los impuestos
                    record.update_taxes()

            if record.move_type == 'out_invoice' and record.partner_id:
                if record.partner_id.category_id and record.partner_id.category_id.filtered(lambda c: c.name == 'GC'):
                    journal_id = self.env['account.journal'].search([
                                ('code', '=', '00009'),
                                ('company_id', '=', record.company_id.id),
                                ('type', '=', 'sale')
                        ], limit=1)
                    if journal_id:
                        record.journal_id = journal_id
                    
    @api.model
    def cron_notify_date_paid(self):
        """Crea actividades para facturas cuya date_paid sea mañana,
        asignadas al usuario que creó la factura (create_uid)."""
        today = fields.Date.context_today(self)
        target = today + relativedelta(days=1)

        # Tipología de actividad "To Do"
        todo_type = self.env.ref("mail.mail_activity_data_todo")
        ir_model_id = self.env["ir.model"]._get_id("account.move")

        # Buscar facturas relevantes (ajustá move_type/state a tu necesidad)
        moves = self.search([
            ("date_paid", "=", target),
            ("move_type", "=", "in_invoice"),
            ("state", "in", ["draft", "posted"]),
            ("state_paid", "!=", "paid"),
        ])

        group = self.env.ref("account_enhancement.group_recordatorio_pago", raise_if_not_found=False)
        if not group or not group.users:
            return  # sin usuarios, no hay a quién notificar

        for move in moves:
            for user in group.users:
                # Evitar duplicados: ¿ya existe una actividad igual?
                existing = self.env["mail.activity"].search_count([
                    ("res_model", "=", "account.move"),
                    ("res_id", "=", move.id),
                    ("activity_type_id", "=", todo_type.id),
                    ("user_id", "=", user.id),
                    ("summary", "=", "Recordatorio: Debe realizar el pago de la factura falta 1 día"),
                ])

                if existing:
                    continue

                # Crear actividad
                self.env["mail.activity"].create({
                    "activity_type_id": todo_type.id,
                    "res_model_id": ir_model_id,
                    "res_id": move.id,
                    "user_id": user.id,
                    "summary": _("Recordatorio: Debe realizar el pago de la factura falta 1 día"),
                    "note": _("La factura %s tiene fecha de pago %s.")
                            % (move.name or move.ref or move.id, move.date_paid),
                    "date_deadline": target,
                })

    @api.onchange('journal_id', 'move_type')
    def _journal_id_system_pdv_afip(self):
        for record in self:
            if record.move_type == 'out_invoice' and record.journal_id and record.state=='draft':
                if record.journal_id.l10n_ar_afip_pos_system == 'FEEWS': #Sistema de Punto de Venta AFIP
                    #BORRAR DE LAS LINEAS EL IVA 21% Y COLOCAR EL IVA EXENTO
                    tax_exento = self.env['account.tax'].search([
                        ('type_tax_use', '=', 'sale'),
                        ('company_id', '=', record.company_id.id),
                        ('tax_group_id.l10n_ar_vat_afip_code', '=', '2')
                    ], limit=1)
                    for line in record.invoice_line_ids:
                        #quitamos el iva 21%
                        taxes_21 = line.tax_ids.filtered(lambda t: t.tax_group_id.l10n_ar_vat_afip_code == '5')
                        if taxes_21:
                            line.tax_ids = [(3, tax.id) for tax in taxes_21]
                        #agregamos el iva exento
                        if tax_exento and tax_exento not in line.tax_ids:
                            line.tax_ids = [(4, tax_exento.id)]
                    #recalcular impuestos
                    record._recompute_tax_lines()
                    record.update_taxes()
                    record._compute_amount()
                    record._compute_tax_totals_json()

    def action_create_account_move_reverse(self):
        """Acción para crear un asiento de reversión desde la vista de factura.
        Solo para facturas de cliente (out_invoice) en estado 'posted'."""
        account_move= []
        for move in self:
            # como agarro los 2 registros en uno solo, me aseguro que ambos sean del mismo tipo y estado
            if move.move_type != 'out_invoice' or move.state != 'posted':
                raise UserError(_("Solo se pueden revertir facturas de cliente (out_invoice) que estén publicadas (posted)."))
        return 
    
    def _verificar_alicuota_nc(self, periodo_actual, periodo_factura):
        for move in self:
            _logger.warning(f"Verificando alícuotas para NC en período actual {periodo_actual} vs período factura {periodo_factura}")
            if periodo_actual != periodo_factura:
                for line in move.invoice_line_ids:
                    for tax in line.tax_ids:
                        _logger.warning(f"Revisando tax {tax.name} con amount_type {tax.amount_type} y amount {tax.amount}")
                        if tax.amount_type == 'percent' and tax.amount != 0:
                            raise ValidationError(_("No se pueden revertir facturas de cliente con alícuotas distintas a 0% en un período diferente al de la factura."))

    #---------------------------
    # AFIP METODOS HEREDADOS
    #---------------------------
    def _normalize_text(self, value):
        value = value or ""
        value = unicodedata.normalize("NFKD", value)
        value = "".join(c for c in value if not unicodedata.combining(c))
        return value.lower()

    def _is_arba_agip_perception(self, tax):
        name = self._normalize_text(tax.name)
        group = self._normalize_text(tax.tax_group_id.name)
        full_name = "%s %s" % (name, group)

        return any(x in full_name for x in [
            "arba",
            "agip",
            "iibb",
            "percep",
            "percepcion",
        ])

    def _get_tax_line_amount_invoice_currency(self, tax_line):
        self.ensure_one()
        if tax_line.currency_id == self.currency_id and tax_line.amount_currency:
            amount = abs(tax_line.amount_currency)
        else:
            amount = abs(tax_line.balance)
        return float_round(amount, precision_digits=2)

    def invoice_map_info_lines_fex(self):
        self.ensure_one()

        lines = super().invoice_map_info_lines_fex()
        # Solo aplicar fix para Factura de Exportación E tipo 19
        if str(self.l10n_latam_document_type_id.code) != "19":
            return lines

        perception_tax_lines = self.line_ids.filtered(
            lambda l: l.tax_line_id and self._is_arba_agip_perception(l.tax_line_id)
        )

        for tax_line in perception_tax_lines:
            amount = self._get_tax_line_amount_invoice_currency(tax_line)

            if not amount:
                continue

            tax_name = tax_line.tax_line_id.name or "Percepción"
            lines.append({
                "codigo": tax_name[:30],
                "umed": "97", #ejemplo de unidad de medida "Otros" (no afecta el cálculo, es solo para cumplir con la estructura requerida por AFIP)
                "ds": tax_name,
                "qty": 0,
                "precio": 0.0,
                "importe": amount,
                "bonif": 0.0,
                "iva_id": None,
                "imp_iva": 0.0,
            })

            _logger.info(
                "WSFEX tipo 19: percepción agregada como item. Factura %s - %s - %.2f",
                self.name,
                tax_name,
                amount,
            )

        return lines
    
    #---------------------------
    # BANNER DE FACTURAS DE PROVEEDOR PRÓXIMAS A VENCER
    #---------------------------
    def _get_vendor_due_banner_payload(self):
        """
        Devuelve el mensaje activo para la barra superior.
        Busca facturas de proveedor publicadas, no pagadas,
        con vencimiento entre hoy y los próximos X días.
        """
        today = fields.Date.context_today(self)

        days_before = 2 # ejemplo: mostrar facturas que vencen en los próximos 2 días

        date_to = today + timedelta(days=days_before)
        bills = self.env['account.move'].sudo().search([
            ('move_type', '=', 'in_invoice'),
            ('state', '=', 'posted'),
            ('payment_state', 'not in', ['paid', 'reversed']),
            ('amount_residual', '>', 0),
            ('invoice_date_due', '>=', today),
            ('invoice_date_due', '<=', date_to),
        ], order='invoice_date_due asc, id asc')

        if not bills:
            return {
                'show': False,
                'message': '',
            }

        bill_parts = []

        for bill in bills[:8]:
            due_date = ''
            if bill.invoice_date_due:
                due_date = bill.invoice_date_due.strftime('%d/%m/%Y')

            amount = formatLang(
                self.env,
                bill.amount_residual,
                currency_obj=bill.currency_id
            )

            bill_parts.append('%s - %s - vence %s - pendiente %s' % (
                bill.name or bill.ref or 'Factura sin número',
                bill.partner_id.name or 'Proveedor sin nombre',
                due_date,
                amount,
            ))

        message = _(
            'ATENCIÓN: Hay %(qty)s factura(s) de proveedor próximas a vencer '
            'entre %(date_from)s y %(date_to)s.'
        ) % {
            'qty': len(bills),
            'date_from': today.strftime('%d/%m/%Y'),
            'date_to': date_to.strftime('%d/%m/%Y'),
        }

        message += '  |  '
        message += '  /  '.join(bill_parts)

        if len(bills) > 8:
            message += _('  /  y %(qty)s factura(s) más...') % {
                'qty': len(bills) - 8,
            }

        return {
            'show': True,
            'message': message,
        }

    def _cron_vendor_bills_due_banner(self):
        """
        Acción planificada.
        Manda la barra a todos los usuarios del grupo Especiales.
        """
        _logger.warning("Ejecutando cron de banner de facturas de proveedor próximas a vencer...")
        payload = self._get_vendor_due_banner_payload()
        _logger.warning("Payload generado para banner: %s", payload)
        self._send_vendor_due_banner_to_special_group(payload)
        _logger.warning("Cron de banner de facturas de proveedor próximas a vencer finalizado.")
        return True

    def _send_vendor_due_banner_to_special_group(self, payload):
        group = self.env.ref(
            'account_enhancement.group_vendor_due_banner',
            raise_if_not_found=False
        )

        if not group:
            _logger.warning("No existe el grupo account_enhancement.group_vendor_due_banner, no se enviará el banner.")
            return True

        users = group.users.filtered(lambda user: user.active and not user.share)

        _logger.warning(
            "Vendor Due Banner - Usuarios a notificar: %s",
            users.mapped('login')
        )

        if not users:
            return True

        Bus = self.env['bus.bus'].sudo()

        for user in users:
            channel = 'vendor_due_banner_%s_%s' % (
                self.env.cr.dbname,
                user.id,
            )

            _logger.warning(
                "Vendor Due Banner - Enviando a usuario=%s canal=%s payload=%s",
                user.login,
                channel,
                payload
            )

            Bus._sendone(channel, 'vendor_due_banner', payload) #ejemplo: channel='vendor_due_banner_mi_basededatos_7' message='vendor_due_banner' payload={'show': True, 'message': 'ATENCIÓN: Hay 3 factura(s) de proveedor próximas a vencer entre 01/01/2024 y 03/01/2024.  |  Factura1 - Proveedor1 - vence 02/01/2024 - pendiente $100.00  /  Factura2 - Proveedor2 - vence 03/01/2024 - pendiente $200.00  /  Factura3 - Proveedor3 - vence 03/01/2024 - pendiente $300.00'})
            
        return True

    #---------------------------
    # REPORTE FACTURAS
    #---------------------------

    def _get_invoice_line_group_map_report(self):
        self.ensure_one()
        grouped = OrderedDict()
        line_map = {}
        for line in self.invoice_line_ids.sorted(lambda l: (l.sequence, l.id)):
            # No agrupar secciones ni notas
            if line.display_type:
                line_map[line.id] = {'show': True, 'quantity': line.quantity, 'price_subtotal': line.price_subtotal}
                continue

            key = (
                line.product_id.id,
                line.product_uom_id.id,
                float_round(line.price_unit or 0.0, precision_digits=6),
                float_round(line.discount or 0.0, precision_digits=6),
                tuple(sorted(line.tax_ids.ids)),
            )
            if key not in grouped:
                grouped[key] = {'first_line_id': line.id, 'quantity': 0.0, 'price_subtotal': 0.0}
                line_map[line.id] = {'show': True, 'quantity': 0.0, 'price_subtotal': 0.0}
            else:
                line_map[line.id] = {'show': False, 'quantity': 0.0, 'price_subtotal': 0.0}

            grouped[key]['quantity'] += line.quantity
            grouped[key]['price_subtotal'] += line.price_subtotal

        for data in grouped.values():
            first_line_id = data['first_line_id']
            line_map[first_line_id]['quantity'] = data['quantity']
            line_map[first_line_id]['price_subtotal'] = data['price_subtotal']
        return line_map
    
    #---------------------------------------
    #
    #      FUNCION PARA VALIDAR BLOCKEO
    #
    #---------------------------------------  
    def validate_invoice_blocked(self):
        for rec in self:
            account_invoice_blocked_config = self.env['account.invoice.block.config'].search([('is_locked', '=', True), ('company_id', '=', rec.company_id.id)], limit=1)
            if account_invoice_blocked_config:  
                block_normal_invoice = account_invoice_blocked_config.block_normal_invoice
                block_electronic_invoice = account_invoice_blocked_config.block_electronic_invoice
                block_export_invoice = account_invoice_blocked_config.block_export_invoice
                if block_normal_invoice and rec.l10n_latam_document_type_id.code in ['1', '6', '11']:
                    raise ValidationError(_("No se puede validar la factura de tipo normal mientras el bloqueo esté activo."))
                if block_electronic_invoice and rec.l10n_latam_document_type_id.code in ['201', '206', '211']:
                    raise ValidationError(_("No se puede validar la factura de tipo electrónica mientras el bloqueo esté activo."))
                if block_export_invoice and rec.l10n_latam_document_type_id.code == '19':
                    raise ValidationError(_("No se puede validar la factura de tipo exportación mientras el bloqueo esté activo."))
                
    #---------------------------------------
    #      FUNCION PARA AFIP
    #---------------------------------------

    def do_pyafipws_request_cae(self):
        for inv in self:
            afip_ws = inv.journal_id.afip_ws
            if not afip_ws:
                continue

            try:
                # Todo el bloque de conexión + request queda bajo control
                ws = inv.company_id.get_connection(afip_ws).connect()

                if not inv.validation_type:
                    msg = (
                        "Factura validada solo localmente por estar en ambiente "
                        "de homologación sin claves de homologación"
                    )
                    inv.write({
                        "afip_auth_mode": "CAE",
                        "afip_auth_code": "68448767638166",
                        "afip_auth_code_due": inv.invoice_date,
                        "afip_result": "",
                        "afip_message": msg,
                    })
                    inv.message_post(body=msg)
                    continue

                invoice_info = inv.map_invoice_info(afip_ws)
                number_parts = self._l10n_ar_get_document_number_parts(
                    inv.l10n_latam_document_number, inv.l10n_latam_document_type_id.code
                )

                if int(invoice_info["ws_next_invoice_number"]) != int(number_parts["invoice_number"]):
                    raise UserError(_('Verifique el número de comprobante. El siguiente es %s')
                                        % invoice_info["ws_next_invoice_number"])

                inv.pyafipws_create_invoice(ws, invoice_info)
                inv.pyafipws_add_info(ws, afip_ws, invoice_info)
                inv.pyafipws_request_autorization(ws, afip_ws)

            except UserError:
                # ya es un mensaje amigable armado antes, lo dejamos pasar tal cual
                raise

            except (socket.timeout, socket.error) as e:
                _logger.warning("AFIP timeout de conexión (socket): %s", e)
                raise UserError(_(
                    "No se pudo conectar con AFIP: el servicio no respondió a tiempo.\n"
                    "Por favor, intente nuevamente en unos minutos."
                ))

            except Exception as e:
                # Detecta timeouts/errores de red que vienen empaquetados
                # dentro de la excepción de pyafipws (suele venir como texto)
                err_txt = str(e).lower()
                is_timeout = (
                    "timed out" in err_txt
                    or "timeout" in err_txt
                    or "connection" in err_txt
                    or (requests_exceptions and isinstance(
                        e, (requests_exceptions.Timeout, requests_exceptions.ConnectionError)
                    ))
                )
                if is_timeout:
                    _logger.warning("AFIP timeout/conexión: %s", e)
                    raise UserError(_(
                        "AFIP no respondió a tiempo. El servicio puede estar "
                        "lento o caído en este momento.\n"
                        "Vuelva a intentar la validación en unos minutos."
                    ))

                _logger.error("Error inesperado consultando AFIP: %s", e)
                raise UserError(_(
                    "Ocurrió un error al comunicarse con AFIP. "
                    "Contacte al administrador si el problema persiste.\n\nDetalle técnico: %s"
                ) % e)

            # A partir de acá seguís igual: validar ws.CAE, ws.Resultado, etc.
            msg = "\n".join([ws.Obs or "", ws.ErrMsg or ""])
            if not ws.CAE or ws.Resultado != "A":
                raise UserError(_("Error de validación AFIP. %s") % msg)

            vto = None
            if hasattr(ws, "Vencimiento"):
                try:
                    vto = datetime.strptime(ws.Vencimiento, "%Y%m%d").date()
                except Exception:
                    vto = datetime.strptime(ws.Vencimiento, "%d/%m/%Y").date()
            if hasattr(ws, "FchVencCAE"):
                try:
                    vto = datetime.strptime(ws.FchVencCAE, "%Y%m%d").date()
                except Exception:
                    vto = datetime.strptime(ws.FchVencCAE, "%d/%m/%Y").date()

            vals = {
                "afip_auth_mode": "CAE",
                "afip_auth_code": ws.CAE,
                "afip_auth_code_due": vto,
                "afip_result": ws.Resultado,
                "afip_message": msg,
                "afip_xml_request": ws.XmlRequest,
                "afip_xml_response": ws.XmlResponse,
            }
            inv.write(vals)
            inv._cr.commit()
    
    

class AccountMoveLineInherit(models.Model):
    _inherit = "account.move.line"
    _description = "Extensión de account.move.line"


    lot_id = fields.Many2one('stock.production.lot', string='Nro Lote')
    debit2 = fields.Float(string="Debe")
    period_cut_locked = fields.Boolean(string="Período de Corte Bloqueado", related='move_id.period_cut_locked', store=True)

    account_id_name = fields.Char(string="Nombre de Cuenta", related="account_id.name", store=True)



    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self.period_cut_locked = vals.get('period_cut_locked', False)
            if self.period_cut_locked:
                raise ValidationError(_("No se pueden crear líneas para un movimiento con 'Período de Corte Bloqueado' activo."))
        lines = super().create(vals_list)
        return lines

    def write(self, vals):
        # QUE DEJE MODIFICAR SI NO TRAE NINGUNA KEYS
        if not vals:
            return super().write(vals)
    
        # PARA QUE DEJE LA IMPRESION DE LOS PDF DE FACTURA, AUNQUE EL USUARIO NO TENGA PERMISO DE EDICION SOBRE LA FACTURA,
        # PERO QUE NO PERMITA OTRAS MODIFICACIONES SI EL PERIODO DE CORTE ESTA BLOQUEADO        
        full_reconcile_id = {'full_reconcile_id'}
        if set(vals.keys()).issubset(full_reconcile_id):
            return super().write(vals)
        for rec in self:
            if rec.period_cut_locked:
                raise ValidationError(_("No se pueden modificar líneas para un movimiento con 'Período de Corte Bloqueado' activo."))
        return super().write(vals)

    def unlink(self):
        for rec in self:
            if rec.period_cut_locked:
                raise ValidationError(_("No se pueden eliminar líneas para un movimiento con 'Período de Corte Bloqueado' activo."))
        return super().unlink()  

    @api.onchange('product_id')
    def _onchange_reinvoicing(self):
        for record in self:
            if record.move_id.invoice_origin:
                original_invoice = self.env['account.move'].search([('name', '=', record.move_id.invoice_origin)], limit=1)

                if original_invoice and original_invoice.move_type == 'out_invoice':
                    if record.move_id.move_type == 'out_invoice':
                        account_move_line = self.env['account.move.line'].search([('move_id', '=', original_invoice.id), ('product_id', '=', record.product_id.id)], limit=1)
                        
                        if account_move_line:
                            record.write({
                                'price_unit': account_move_line.price_unit,
                                'discount': account_move_line.discount,

                            })


    @api.onchange('product_id', 'move_id.partner_id')
    def _onchange_product_id(self):
        super()._onchange_product_id()
        if self.move_id.move_type in ['out_invoice', 'out_refund'] and self.move_id.state == 'draft': # ventas y notas de credito en estado borrador
            if self.product_id and self.product_id.active_alternative:
                partner = self.move_id.partner_id
                if partner and partner not in self.product_id.excluyent_partner_ids:
                    name = f'[{self.product_id.default_code}] {self.product_id.name_alternative}'.strip()    
                    self.name = name
            elif self.product_id and self.product_id.default_code in ('DF', 'DCA'):
                name = f'[{self.product_id.default_code}] {self.product_id.name}'.strip()
                if self.product_id.default_code == 'DF':
                    name = f'Descuento financiero xx%'
                elif self.product_id.default_code == 'DCA':
                    name = f'Descuento comercial x%'
                self.name = name

    @api.onchange('product_id')
    def _onchange_delete_taxs(self):
        for record in self:
            if record.product_id:
                if record.product_id.id == 35269:
                    record.tax_ids = [(5, 0, 0)]

    @api.onchange('debit2')
    def onchange_debit2(self):
        for record in self:
            if record.debit2:
                raise UserError(f'Valor actual: {record.debit2}')
    
    def _forzar_reemplazo_product_id_con_nueve(self):
        for line in self:
            line._forzar_reemplazo_product_id(nueve=True)
                
    def _forzar_reemplazo_product_id_sin_nueve(self):
        for line in self:
            line._forzar_reemplazo_product_id(nueve=False)

    def _forzar_reemplazo_product_id(self, nueve=False):
        self.ensure_one()
        if self.product_id and self.product_id.default_code:
            if nueve:        
                if self.product_id.default_code[0] == '9':
                    return False
                search_code = f'9{self.product_id.default_code}'
            else:
                if self.product_id.default_code[0] != '9':
                    return False
                search_code = self.product_id.default_code[1:]
            product_replace = self.env['product.product'].search([('default_code', '=', search_code)], limit=1)
            if product_replace:
                name_product = f'[{product_replace.default_code}] {product_replace.name}'
                #ahora actualizo apuntes contable que tenga el mismo producto de la factura
                sql_move = "UPDATE account_move_line SET name = %s WHERE move_id = %s AND name = %s" # apuntes contables
                self.env.cr.execute(sql_move, (name_product, self.move_id.id, self.name))
                #actualizo el product_id
                sql = "UPDATE account_move_line SET product_id = %s WHERE id = %s"
                self.env.cr.execute(sql, (product_replace.id, self.id))
                if self.sale_line_ids:
                    # actualizo el sale_order_line si existe
                    sql_sale_order = "UPDATE sale_order_line SET product_id = %s, name = %s WHERE id = %s"
                    self.env.cr.execute(sql_sale_order, (product_replace.id, name_product, self.sale_line_ids.id))
            else:
                raise ValidationError(f'No se encontró producto de reemplazo con código {search_code} para el producto {self.product_id.default_code}')     
            
    def action_open_balance_transfer_wizard(self):
        action = self.env.ref(
            'account_enhancement.action_account_move_line_balance_transfer_wizard'
        ).read()[0]

        wizard = self.env['account.move.balance.transfer.wizard'].with_context(
            active_model='account.move.line',
            active_ids=self.ids,
        ).create({})

        action.update({
            'res_id': wizard.id,
            'target': 'new',
            'view_mode': 'form',
        })
        return action
    
    def _is_target_zero_line(self):
        self.ensure_one()

        currency = self.company_id.currency_id

        return (
            self.account_id
            and self.account_id.code == '1.1.5.01.011'
            and currency.is_zero(self.debit)
            and currency.is_zero(self.credit)
            and currency.is_zero(self.amount_currency)
            and not self.display_type
        )
 
                        
class WmsCode(models.Model):
    _name = "wms.code"
    _description = "Código WMS"

    name = fields.Char("Código", required=True)


class AccountPaymentInherit(models.TransientModel):
    _inherit = 'account.payment.mass.transfer'


    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        if self._context.get('active_model') != 'account.payment':
            raise UserError(_("The register payment wizard should only be called on account.payment records."))
        payments = self.env['account.payment'].browse(self._context.get('active_ids', []))
        checks = payments.filtered(lambda x: x.payment_method_line_id.code == 'new_third_party_checks')
        if not all(check.state == 'posted' for check in checks):
            raise UserError(_("All the selected checks must be posted"))
        self.filtered(lambda x: x.payment_method_line_id.code in ['in_third_party_checks', 'out_third_party_checks'])
        if not checks[0].l10n_latam_check_current_journal_id.inbound_payment_method_line_ids.filtered(
                lambda x: x.code == 'in_third_party_checks'):
            raise UserError(_("Checks must be on a third party checks journal to be transfered by this wizard"))
        res['journal_id'] = checks[0].l10n_latam_check_current_journal_id.id
        return res
    
class AccountMoveReversalInherit(models.TransientModel):
    _inherit = 'account.move.reversal'


    def _prepare_default_reversal(self, move):
        vals = super()._prepare_default_reversal(move)
        if self.refund_method in ['modify', 'cancel']:
            vals['auto_post'] = 'no' 
        return vals

    def reverse_moves(self):
        action = super().reverse_moves()
        new_moves = self.new_move_ids

        today = fields.Date.context_today(self)
        credit_notes = self.env['account.move'].search([
            ('reversed_entry_id', 'in', self.move_ids.ids),
            ('move_type', '=', 'out_refund')], limit=1)
        
        invoice_date = None
        for move in self.move_ids:
            invoice_date = move.invoice_date

        # rango de fecha cambiar a periodo ejemplo solo se puede quitar las perceppcion_iibb si estamos en el mismo mes
        periodo_actual = today.month
        if invoice_date:
            periodo_factura = invoice_date.month

        if credit_notes and self.refund_method == 'modify':
            if periodo_actual != periodo_factura:
                self._delete_impuestos_perceppcion_iibb(credit_notes)
                credit_notes.update_taxes()
                credit_notes._compute_amount()
                credit_notes.action_post()
                # Conciliación entre factura original y NC (para que cambie el payment_state)
                for origin in self.move_ids:
                    cns = credit_notes.filtered(lambda m: m.reversed_entry_id == origin and m.state == 'posted')
                    if not cns:
                        continue
                    receiv_pay_lines = (origin.line_ids + cns.line_ids).filtered(
                        lambda l: l.account_id.internal_type in ('receivable', 'payable') and not l.reconciled
                    )
                    if receiv_pay_lines:
                        if hasattr(receiv_pay_lines, 'auto_reconcile_lines'):
                            receiv_pay_lines.auto_reconcile_lines()
                        else:
                            receiv_pay_lines.reconcile()
                    origin.write({'payment_state': 'reversed'})
        for new_move in new_moves:
            invoice_date = new_move.invoice_date if new_move else None
            if self.refund_method == 'refund':
                if not new_move:
                    return action
                self._delete_impuestos_perceppcion_iibb(new_move)
            else:
                if periodo_actual != periodo_factura:
                    self._delete_impuestos_perceppcion_iibb(new_move)
            new_move.update_taxes()
        return action
                
    def _delete_impuestos_perceppcion_iibb(self, move):
        Tax = self.env['account.tax'].with_company(move.company_id)
        target_taxes = Tax.search([
            ('company_id', '=', move.company_id.id),
            '|',
            ('tax_group_id.name', 'ilike', 'Perc IIBB AGIP'),
            ('tax_group_id.name', 'ilike', 'Perc IIBB ARBA'),
        ])
        target_ids = set(target_taxes.ids)

        for line in move.invoice_line_ids.filtered(lambda l: not l.display_type):
            kept = line.tax_ids.filtered(lambda t: t.id not in target_ids)
            line.write({'tax_ids': [(6, 0, kept.ids)]})
        
#SOLO DEBERIA ESTAR ACTIVO PARA EL SERVIDOR DE TEST PARA HACER PRUEBAS CON AFIP
# class AccountJournalInherit(models.Model):
#    _inherit = 'account.journal'

#    @api.depends("l10n_ar_afip_pos_system")
#    def _compute_afip_ws(self):
#        """Depending on AFIP POS System selected set the proper AFIP WS"""
#        type_mapping = self._get_type_mapping()
#        for rec in self:
#            rec.afip_ws = False
