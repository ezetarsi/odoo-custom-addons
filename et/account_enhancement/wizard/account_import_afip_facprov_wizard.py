# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
import base64
import re
import unicodedata
from io import BytesIO
from datetime import datetime, date
from openpyxl import load_workbook
import logging
_logger = logging.getLogger(__name__)


class AccountImportAfipFacprovWizard(models.TransientModel):
    _name = 'account.import.afip.facprov.wizard'
    _description = 'Wizard: Importar Comprobantes AFIP (Proveedor) a Account Move'

    file = fields.Binary('Archivo Excel', required=True)
    company_id = fields.Many2one('res.company', 'Compañía', required=True,
                              default=lambda self: self.env.company)
    

    # ---------------- HELPERS ----------------
    def _norm(self, txt: str) -> str:
        txt = (txt or "").strip().lower()
        # quitar tildes
        txt = "".join(c for c in unicodedata.normalize("NFD", txt) if unicodedata.category(c) != "Mn")
        return txt

    def _sign_from_tipo(self, tipo) -> int:
        """
        Devuelve +1 si suma IVA, -1 si resta IVA.
        Soporta cosas como:
        '1 - Factura A'
        '51 - Factura A Operación Sujeta a Retención'
        '3 - Nota de Crédito A ...'
        """
        s = self._norm(str(tipo))

        # si viene con "NN - ....", quedate con lo que está después del guion (pero no es obligatorio)
        m = re.match(r"^\s*(\d+)\s*-\s*(.*)$", s)
        desc = m.group(2) if m else s

        # prioridad: si dice crédito, siempre resta
        if "nota de credito" in desc or desc.startswith("nc"):
            return -1

        # débito y factura suman
        if "nota de debito" in desc or "factura" in desc or desc.startswith("nd") or desc.startswith("fc"):
            return +1

        # fallback: si no se reconoce, lo tratás como suma (o levantás warning)
        return +1    
    
    def _extract_tipo_num(self, value):
        """
        Devuelve el número inicial del campo Tipo.
        Ejemplos:
        '1 - Factura A'  -> 1
        '11 - Factura C' -> 11
        '3 - Nota de Crédito A' -> 3
        11.0 -> 11
        """
        if value in (None, '', False):
            return False

        # Si Excel lo trae como número
        if isinstance(value, (int, float)):
            try:
                return int(value)
            except Exception:
                return False

        text = str(value).strip()

        # Caso típico: "11 - Factura C"
        m = re.match(r'^\s*(\d+)', text)
        return int(m.group(1)) if m else False

    def _to_float(self, v):
        if v in (None, '', False):
            return 0.0
        try:
            # openpyxl suele traer floats/ints; si viene string con coma, normalizamos
            if isinstance(v, str):
                v = v.replace('.', '').replace(',', '.') if v.count(',') == 1 else v
            return float(v)
        except Exception:
            return 0.0

    def _to_date(self, v):
        if not v:
            return False
        if isinstance(v, date) and not isinstance(v, datetime):
            return v
        if isinstance(v, datetime):
            return v.date()
        if isinstance(v, str):
            v = v.strip()
            # AFIP suele venir dd/mm/yyyy
            for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"):
                try:
                    return datetime.strptime(v, fmt).date()
                except Exception:
                    continue
        return False

    def _norm_cuit(self, v):
        if not v:
            return False
        digits = re.sub(r"\D", "", str(v))
        return digits or False

    def _find_header_row(self, ws, max_scan=50):
        """
        Busca una fila que contenga al menos: 'Fecha', 'Tipo', 'Punto de Venta', 'Imp. Total'
        """
        must = {'FECHA', 'TIPO', 'PUNTO DE VENTA', 'NETO GRAVADO TOTAL', 'IMP. TOTAL'}
        for r in range(1, min(ws.max_row, max_scan) + 1):
            row = []
            for c in range(1, ws.max_column + 1):
                val = ws.cell(r, c).value
                if val:
                    row.append(str(val).strip().upper())
            if must.issubset(set(row)):
                return r
        return False

    def _build_col_map(self, ws, header_row):
        col_by_name = {}
        for c in range(1, ws.max_column + 1):
            val = ws.cell(header_row, c).value
            if not val:
                continue
            col_by_name[str(val).strip().upper()] = c
        return col_by_name

    def _col(self, col_map, name):
        return col_map.get(name.strip().upper())

    def _find_currency(self, moneda):
        """AFIP informa la moneda con su código ISO ('USD', 'EUR'...) o con '$' para pesos.
        Buscamos por nombre y por código AFIP antes de caer al símbolo, porque en Odoo el
        símbolo '$' lo comparten el peso y el dólar y por lo tanto no identifica la moneda."""
        name = str(moneda or '').strip().upper()
        if not name:
            return self.env['res.currency']
        Currency = self.env['res.currency']
        return (Currency.search([('name', '=', name)], limit=1) or
                Currency.search([('l10n_ar_afip_code', '=', name)], limit=1) or
                Currency.search([('symbol', '=', moneda)], limit=1))

    def _get_purchase_vat_tax(self, rate, company_id):
        tax = self.env['account.tax'].search([
            ('type_tax_use', '=', 'purchase'),
            ('company_id', '=', company_id.id),
            ('amount', '=', rate),
            ('active', '=', True)], limit=1)
        return tax

    def _neto_col(self, ws, col_map, row, name):
        # Lee el importe de una columna de base por su nombre; 0.0 si la columna no existe.
        c = self._col(col_map, name)
        return self._to_float(ws.cell(row, c).value) if c else 0.0

    def _get_purchase_tax_by_name(self, name, company_id):
        # Busca el impuesto de compra por nombre. Hace falta para 'IVA 0%', que comparte
        # amount = 0 con 'IVA Exento', 'IVA No Gravado' e 'IVA No Corresponde', asi que
        # buscarlo por importe devolveria cualquiera de ellos.
        domain = [
            ('type_tax_use', '=', 'purchase'),
            ('company_id', '=', company_id.id),
            ('active', '=', True),
        ]
        Tax = self.env['account.tax']
        return (Tax.search(domain + [('name', '=', name)], limit=1) or
                Tax.search(domain + [('name', 'ilike', name)], limit=1))

    # ---------------- IMPORT PRINCIPAL ----------------
    def import_data(self):
        self.ensure_one()

        if not self.file:
            raise UserError(_("Debe adjuntar un archivo Excel (.xlsx)."))

        try:
            data = base64.b64decode(self.file)
        except Exception as e:
            raise UserError(_("No se pudo decodificar el archivo.\nDetalle: %s") % e)

        try:
            wb = load_workbook(BytesIO(data), data_only=True)
        except Exception as e:
            raise UserError(_("No se pudo leer el Excel. Asegúrese que sea .xlsx válido.\nDetalle: %s") % e)

        ws = wb[wb.sheetnames[0]]
        header_row = self._find_header_row(ws)
        if not header_row:
            raise UserError(_("No se encontró la fila de encabezados. Se esperaba un formato AFIP 'Mis Comprobantes Recibidos'."))

        # Columnas necesarias
        col_map = self._build_col_map(ws, header_row)
        c_fecha = self._col(col_map, 'Fecha')
        c_tipo = self._col(col_map, 'Tipo')
        c_pv = self._col(col_map, 'Punto de Venta')
        c_nro = self._col(col_map, 'Número Desde')
        c_cae = self._col(col_map, 'Cód. Autorización')
        c_emisor_doc = self._col(col_map, 'Nro. Doc. Emisor')
        c_emisor_name = self._col(col_map, 'Denominación Emisor')
        c_moneda = self._col(col_map, 'Moneda')
        c_tc = self._col(col_map, 'Tipo Cambio')
        c_total = self._col(col_map, 'Imp. Total')
        c_company = self._col(col_map, 'Nro. Doc. Receptor')

        if not all([c_fecha, c_tipo, c_pv, c_nro, c_emisor_doc, c_total]):
            raise UserError(_("Faltan columnas clave (Fecha/Tipo/Punto de Venta/Número Desde/Nro. Doc. Emisor/Imp. Total)."))

        # IVA bases + IVA
        iva_rates = [
            (0.0,  'Neto Grav. IVA 0%',   'IVA 0%'),
            (2.5,  'Neto Grav. IVA 2,5%', 'IVA 2,5%'),
            (5.0,  'Neto Grav. IVA 5%',   'IVA 5%'),
            (10.5, 'Neto Grav. IVA 10,5%','IVA 10,5%'),
            (21.0, 'Neto Grav. IVA 21%',  'IVA 21%'),
            (27.0, 'Neto Grav. IVA 27%',  'IVA 27%'),
        ]
        c_ng = self._col(col_map, 'Neto No Gravado')
        c_ex = self._col(col_map, 'Op. Exentas')

        Move = self.env['account.move'].with_company(self.company_id)
        created_move_ids = []
        missing_taxes = set()
        move_type = 'in_invoice'
        fila_no_registrada = ""
        # Recorremos filas de datos
        for r in range(header_row + 1, ws.max_row + 1):
            fecha = self._to_date(ws.cell(r, c_fecha).value)
            if not fecha:
                continue
            p_venta = ws.cell(r, c_pv).value
            num_fac = ws.cell(r, c_nro).value
            tipo = ws.cell(r, c_tipo).value
            tipo_code = self._extract_tipo_num(tipo)
            company_nif = ws.cell(r, c_company).value 
            company_actual = self.env.company.partner_id.vat
            tipo_cambio = ws.cell(r, c_tc).value 
            tipo_cambio = self._to_float(tipo_cambio) if tipo_cambio else 1.0
            emisor_cuit = self._norm_cuit(ws.cell(r, c_emisor_doc).value)
            partners = self.env['res.partner'].search([]) 
            partner = False  
            company_id = self.env['res.company'].search([('partner_id.vat', '=', self._norm_cuit(company_nif))], limit=1)
            tipo_comprobante = self.env['l10n_latam.document.type'].search([('code', '=', tipo_code)], limit=1)
            journal_id = False
            currency = False
            account_id = False
            moneda_symbol = ws.cell(r, c_moneda).value
            numero_factura = f"{int(p_venta):04d}-{int(num_fac):08d}"
            # VALIDACIONES
            if not tipo_comprobante:
                fila_no_registrada += f"\n , Fila: {r} - Tipo de comprobante inválido o no soportado: '{tipo}'."
                continue
            # tipo comprobante B no registra factura
            if tipo_comprobante.l10n_ar_letter == 'B':
                fila_no_registrada += f"\n , Fila: {r} - El tipo de comprobante B no se registra en el sistema."
                continue
            #INFORMACION DE LA FACTURA
            move_type = 'in_invoice'
            if tipo_comprobante.internal_type == 'credit_note':
                move_type = 'in_refund'

            if company_nif and company_actual and self._norm_cuit(company_nif) != self._norm_cuit(company_actual):
                raise ValidationError("Esta intentando verificar facturas que no corresponden a la compañía actual.")
            # Buscar proveedor
            for p in partners:
                if p.vat:
                    if self._norm_cuit(p.vat) == emisor_cuit:
                        partner = p
                        break
            if not partner:
                fila_no_registrada += f"\n , Fila: {r} - No se encontró el proveedor con CUIT: {emisor_cuit}"
                continue
            if not partner.diario_prov_afip_import_id:
                fila_no_registrada += f"\n , Fila: {r} - El proveedor {partner.name} no tiene configurado el diario para Facturas AFIP Import."
                continue
            if not partner.cuenta_prov_afip_import_id:
                fila_no_registrada += f"\n , Fila: {r} - El proveedor {partner.name} no tiene configurada la cuenta para Facturas AFIP Import."
                continue
            # Sin una cuenta a pagar del tipo correcto Odoo no puede generar la
            # contrapartida y el comprobante sale descuadrado.
            cuenta_pagar = partner.with_company(self.company_id).property_account_payable_id
            if cuenta_pagar.user_type_id.type != 'payable':
                fila_no_registrada += f"\n , Fila: {r} - La 'Cuenta a pagar' del proveedor {partner.name} es {cuenta_pagar.code or 'SIN DEFINIR'} ({cuenta_pagar.user_type_id.name or '-'}); tiene que ser una cuenta de tipo 'A pagar'."
                continue
            fac_proveedor = self.env['account.move'].search([('name', 'ilike', numero_factura), ('partner_id', '=', partner.id), ('company_id', '=', company_id.id), ('move_type', '=', move_type)], limit=1)                     
            if fac_proveedor:
                continue
            
            if partner.diario_prov_afip_import_id == 'lavalle':
                diario_name = 'FACTURAS PROVEEDORES LAVALLE'
            elif partner.diario_prov_afip_import_id == 'smile':
                diario_name = 'FACTURAS PROVEEDORES SMILES'
            else:
                diario_name = 'FACTURAS PROVEEDORES DEPOSITO'
            journal_id = self.env['account.journal'].search([('name', '=', diario_name), ('company_id', '=', company_id.id)], limit=1)
            if not journal_id:
                fila_no_registrada += f"\n , Fila: {r} - No se encontró el diario '{diario_name}' de la compañía {company_id.name}."
                continue
            
            account_id = partner.cuenta_prov_afip_import_id
            account_id = self.env['account.account'].search([('code', '=', account_id.code), ('company_id', '=', company_id.id)], limit=1)
            if not account_id:
                fila_no_registrada += f"\n , Fila: {r} - No se encontró la cuenta para Facturas de Proveedores: {partner.cuenta_prov_afip_import_id.name}"
                continue

            # Moneda
            if not tipo_cambio or tipo_cambio == 1:
                currency = self.company_id.currency_id
            else:
                currency = self._find_currency(moneda_symbol)
                if not currency:
                    fila_no_registrada += f"\n , Fila: {r} - No se encontró una moneda activa '{moneda_symbol}' (tipo de cambio {tipo_cambio})."
                    continue
                
            #LINEAS 
            # Como separar el tip                
            # Construcción de líneas
            lines = []
            alicuota_sin_impuesto = None

            # Comprobante sin IVA: AFIP manda toda la base en 'Neto Grav. IVA 0%' y no hay
            # ninguna otra base. En ese caso se registra una sola línea con la cuenta
            # configurada del proveedor por el Imp. Total, igual que en los letra C.
            solo_iva_0 = (
                self._neto_col(ws, col_map, r, 'Neto Grav. IVA 0%') > 0 and
                not any(self._neto_col(ws, col_map, r, nombre) > 0
                        for tasa, nombre, _iva_col in iva_rates if tasa) and
                self._neto_col(ws, col_map, r, 'Neto No Gravado') <= 0 and
                self._neto_col(ws, col_map, r, 'Op. Exentas') <= 0
            )

            # Bases por alícuota
            for rate, neto_col_name, iva_col_name in iva_rates:
                if not rate and solo_iva_0:
                    # la base al 0% se agrega más abajo, tomando el Imp. Total
                    continue
                c_neto = self._col(col_map, neto_col_name)
                if not c_neto:
                    continue
                neto = self._to_float(ws.cell(r, c_neto).value)
                if neto <= 0:
                    continue

                line = {
                    'name': ' ',
                    'account_id': account_id.id,
                    'quantity': 1.0,
                    'price_unit': neto,
                }

                if iva_col_name:
                    # el 0% no se puede resolver por importe: se busca por nombre
                    tax = (self._get_purchase_vat_tax(rate, company_id) if rate
                           else self._get_purchase_tax_by_name(iva_col_name, company_id))
                    if not tax:
                        # antes se creaba la línea sin ningún impuesto y el asiento quedaba descuadrado
                        missing_taxes.add(rate)
                        alicuota_sin_impuesto = rate
                        break
                    line['tax_ids'] = [(6, 0, [tax.id])]

                lines.append((0, 0, line))

            if alicuota_sin_impuesto is not None:
                fila_no_registrada += f"\n , Fila: {r} - No hay un impuesto de compra activo con alícuota {alicuota_sin_impuesto}% en la compañía {company_id.name}."
                continue

            if solo_iva_0:
                tax = self._get_purchase_tax_by_name('IVA 0%', company_id)
                if not tax:
                    fila_no_registrada += f"\n , Fila: {r} - No se encontró el impuesto 'IVA 0%' en la compañía {company_id.name}."
                    continue
                import_total = self._to_float(ws.cell(r, c_total).value) if c_total else 0.0
                lines.append((0, 0, {
                    'name': ' ',
                    'account_id': account_id.id,
                    'quantity': 1.0,
                    'price_unit': import_total,
                    'tax_ids': [(6, 0, [tax.id])],
                }))

            # Neto no gravado
            if c_ng:
                ng = self._to_float(ws.cell(r, c_ng).value)
                if ng > 0:
                    tax = self.env['account.tax'].search([
                        ('type_tax_use', '=', 'purchase'),
                        ('company_id', '=', company_id.id),
                        ('name', 'ilike', 'IVA No Gravado'),
                        ('active', '=', True)], limit=1)
                    if not tax:
                        fila_no_registrada += f"\n , Fila: {r} - No se encontró el impuesto 'IVA No Gravado' en la compañía {company_id.name}."
                        continue
                    lines.append((0, 0, {
                        'name': ' ',
                        'account_id': account_id.id,
                        'quantity': 1.0,
                        'price_unit': ng,
                        'tax_ids': [(6, 0, [tax.id])]
                    }))

            # Exentas
            if c_ex:
                ex = self._to_float(ws.cell(r, c_ex).value)
                if ex > 0:
                    tax = self.env['account.tax'].search([
                        ('type_tax_use', '=', 'purchase'),
                        ('company_id', '=', company_id.id),
                        ('name', 'ilike', 'IVA Exento'),
                        ('active', '=', True)], limit=1)
                    if not tax:
                        fila_no_registrada += f"\n , Fila: {r} - No se encontró el impuesto 'IVA Exento' en la compañía {company_id.name}."
                        continue
                    lines.append((0, 0, {
                        'name': ' ',
                        'account_id': account_id.id,
                        'quantity': 1.0,
                        'price_unit': ex,
                        'tax_ids': [(6, 0, [tax.id])],
                    }))
            
            # Factura o nota de credito de letras C
            if tipo_comprobante.l10n_ar_letter == 'C':
                tax = self.env['account.tax'].search([
                    ('type_tax_use', '=', 'purchase'),
                    ('company_id', '=', company_id.id),
                    ('name', 'ilike', 'IVA No Corresponde'),
                    ('active', '=', True)], limit=1)
                if not tax:
                    fila_no_registrada += f"\n , Fila: {r} - No se encontró el impuesto 'IVA No Corresponde' en la compañía {company_id.name}."
                    continue
                import_total = self._to_float(ws.cell(r, c_total).value) if c_total else 0.0
                lines.append((0, 0, {
                    'name': ' ',
                    'account_id': account_id.id,
                    'quantity': 1.0,
                    'price_unit': import_total,
                    'tax_ids': [(6, 0, [tax.id])]
                }))

            vals = {
                'move_type': move_type,
                'company_id': self.company_id.id,
                'journal_id': journal_id.id,
                'l10n_latam_document_type_id': tipo_comprobante.id,
                'partner_id': partner.id,
                'invoice_date': fecha,
                'date': fecha,
                'currency_id': currency.id,
                'invoice_line_ids': lines,
                'l10n_latam_document_number': numero_factura,
            }
            move_env = Move
            if currency != self.company_id.currency_id:
                # 'l10n_ar_currency_rate' deja fijada la cotización de AFIP en el comprobante
                # (l10n_ar_ux la vuelve a aplicar al confirmar). 'force_rate' en el contexto es
                # lo que hace que TODAS las líneas -neto, IVA y contrapartida- se conviertan con
                # esa misma cotización durante el create; sin él Odoo usa la cotización del día
                # y el asiento puede quedar descuadrado.
                # 'computed_currency_rate' no se escribe: es un campo calculado no almacenado
                # (l10n_ar_ux/models/account_move.py) y el valor se descarta.
                vals['l10n_ar_currency_rate'] = tipo_cambio
                move_env = Move.with_context(force_rate=tipo_cambio)

            # Cada comprobante se crea dentro de su propio savepoint: si Odoo rechaza uno
            # (asiento descuadrado, cuenta mal configurada, etc.) se descarta esa fila sola
            # y se informa, en vez de abortar la transaccion y perder toda la importacion.
            try:
                with self.env.cr.savepoint():
                    move = move_env.create(vals)
            except Exception as e:
                self.env.cache.invalidate()
                _logger.exception('Error importando fila %s (%s)', r, numero_factura)
                # Datos de configuracion del proveedor: son los que determinan si Odoo
                # puede armar la contrapartida del comprobante.
                p = partner.with_company(self.company_id)
                diag = (
                    f"[cuenta linea: {account_id.code} ({account_id.user_type_id.name})"
                    f" | cuenta a pagar: {p.property_account_payable_id.code or 'SIN DEFINIR'}"
                    f" ({p.property_account_payable_id.user_type_id.name or '-'})"
                    f" | plazo de pago: {p.property_supplier_payment_term_id.name or 'inmediato'}"
                    f" | lineas: {len(lines)}]"
                )
                fila_no_registrada += f"\n , Fila: {r} - No se pudo crear {numero_factura} de {partner.name}: {e} {diag}"
                continue
            created_move_ids.append(move.id)


        if len(fila_no_registrada) > 0 and created_move_ids:
            response = {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': 'Atención',
                    'message': f'Se importaron {len(created_move_ids)} - Fac. Proveedor. Sin embargo, Estas filas no se pudieron importar:\n{fila_no_registrada}',
                    'type': 'warning',
                    'sticky': True,
                    'timeout': 15000,
                    'next': {
                        'type': 'ir.actions.act_window',
                        'name': _('Comprobantes Factura Importados'),
                        'res_model': 'account.move',
                        'view_mode': 'tree,form',
                        'views': [(False, 'list'), (False, 'form')],
                        'domain': [('id', 'in', created_move_ids)],
                        'target': 'current',
                    }
                }
            }
        elif len(fila_no_registrada) > 0 and not created_move_ids:
            response = {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': 'Atención',
                    'message': f'No se importó ninguna Factura de Proveedor. Estas filas no se pudieron importar:\n{fila_no_registrada}',
                    'type': 'warning',
                    'sticky': True,
                    'timeout': 15000,  
                    'next': {'type': 'ir.actions.act_window_close' }
                }
            }
        elif created_move_ids and not len(fila_no_registrada) > 0:
            response = {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': 'Éxito',
                    'message': f'Se importaron {len(created_move_ids)} Facturas de Proveedor correctamente.',
                    'type': 'success',
                    'sticky': True,
                    'timeout': 15000,
                    'next': {
                        'type': 'ir.actions.act_window',
                        'name': _('Comprobantes Factura Importados'),
                        'res_model': 'account.move',
                        'view_mode': 'tree,form',
                        'views': [(False, 'list'), (False, 'form')],
                        'domain': [('id', 'in', created_move_ids)],
                        'target': 'current',
                    }
                }
            }
        else:
            response = {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': 'Información',
                    'message': 'No se encontró ninguna Factura de Proveedor Pendiente a importar.',
                    'type': 'info',
                    'sticky': True,
                    'timeout': 15000,
                    'next': {'type': 'ir.actions.act_window_close' }
                }
            }
        return response
    
    def calculate_iva(self):
        """lee el archivo excel y sumar la columna Total IVA"""
        self.ensure_one()

        if not self.file:
            raise UserError(_("Debe adjuntar un archivo Excel (.xlsx)."))

        try:
            data = base64.b64decode(self.file)
        except Exception as e:
            raise UserError(_("No se pudo decodificar el archivo.\nDetalle: %s") % e)

        try:
            wb = load_workbook(BytesIO(data), data_only=True)
        except Exception as e:
            raise UserError(_("No se pudo leer el Excel. Asegúrese que sea .xlsx válido.\nDetalle: %s") % e)

        ws = wb[wb.sheetnames[0]]
        header_row = self._find_header_row(ws)
        if not header_row:
            raise UserError(_("No se encontró la fila de encabezados. Se esperaba un formato AFIP 'Mis Comprobantes Recibidos'."))

        # Columnas necesarias
        col_map = self._build_col_map(ws, header_row)
        c_iva_total = self._col(col_map, 'Total IVA')
        c_tipo = self._col(col_map, 'Tipo')
        c_tipo_cambio = self._col(col_map, 'Tipo Cambio')

        if not c_iva_total or not c_tipo:
            raise UserError(_("Faltan columnas clave (Total IVA o Tipo)."))

        total_iva = 0.0
        # Recorremos filas de datos
        for r in range(header_row + 1, ws.max_row + 1):
            tipo = ws.cell(r, c_tipo).value
            if not tipo:
                continue
            else:
                iva = self._to_float(ws.cell(r, c_iva_total).value)
                tipo_cambio = self._to_float(ws.cell(r, c_tipo_cambio).value)
                if tipo_cambio and tipo_cambio != 1:
                    iva *= tipo_cambio
                sign = self._sign_from_tipo(tipo)
                total_iva += sign * iva
        total_iva = round(total_iva, 2)
        total_iva_str = "{:,.2f}".format(total_iva).replace(",", "X").replace(".", ",").replace("X", ".")
        wiz = self.env["pop.up.message.wizard"].create({
            "message": _("El total de IVA en el archivo es: $ %s") % total_iva_str
        })
        return {
            "type": "ir.actions.act_window",
            "res_model": "pop.up.message.wizard",
            "view_mode": "form",
            "res_id": wiz.id,
            "target": "new",
        }
