# -*- coding: utf-8 -*-
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
from datetime import datetime,date,timedelta
from dateutil import relativedelta
from io import StringIO
import base64
import csv
import logging
import re
import zipfile
import io
from odoo.tools.float_utils import float_round
_logger = logging.getLogger(__name__)

class AccountExportArba(models.Model):
    _name = 'account.export.arba'
    _description = 'account export arba'

    name = fields.Char('Name')
    date_from = fields.Date('Fecha desde')
    date_to = fields.Date('Fecha hasta')
    export_percep_arba_data = fields.Text('Contenidos archivo ARBA')
    export_nc_percep_arba_data = fields.Text('Contenidos archivo ARBA Credito')
    export_retenc_arba_data = fields.Text('Contenidos archivo ARBA Retenciones')
    company_id = fields.Many2one('res.company','Compañía')
    state = fields.Selection([('draft','Borrador'),('done','Hecho'),],string='Estado',default='draft',copy=False,readonly=False)
    move_lines_ids_txt = fields.Text('move_ids')
    move_lines_ids = fields.One2many('account.move.line','id','Movimientos',_compute="list_move_lines")
    export_percep_arba_filename = fields.Char('Percepciones ARBA',compute='_compute_files')
    export_percep_arba_file = fields.Binary('Percepciones ARBA', readonly=True)
    export_nc_percep_arba_filename = fields.Char('NC Percepciones ARBA',compute='_compute_files')
    export_nc_percep_arba_file = fields.Binary('NC Percepciones ARBA',readonly=True)    
    export_retenc_arba_filename = fields.Char('Retenciones ARBA',compute='_compute_files')
    export_retenc_arba_file = fields.Binary('Retenciones ARBA',readonly=True)  
    #GENERAR ZIP
    export_archive_arba_zip = fields.Binary('Archivo Percepciones ARBA ZIP', readonly=True)
    export_archive_arba_zip_filename = fields.Char('Archivo Percepciones ARBA ZIP', default='ARBA_Percepciones.zip')
    export_archive_arba_ret_zip = fields.Binary('Archivo Retenciones ARBA ZIP', readonly=True)
    export_archive_arba_ret_zip_filename = fields.Char('Archivo Retenciones ARBA ZIP', default='ARBA_Retenciones.zip')
    numero_correlativo = fields.Integer('Número correlativo', default=1)
    

    @api.depends('export_percep_arba_data','export_nc_percep_arba_data','export_retenc_arba_data')
    def _compute_files(self):
        self.ensure_one()
        # segun vimos aca la afip espera "ISO-8859-1" en vez de utf-8
        # http://www.planillasutiles.com.ar/2015/08/
        # como-descargar-los-archivos-de.html
        #if self.export_arba_data:
        self.export_percep_arba_filename = 'Perc IIBB ARBA Aplicada.txt'
        if self.export_percep_arba_data:
           self.export_percep_arba_file = base64.encodestring(self.export_percep_arba_data.encode('ISO-8859-1'))
        self.export_nc_percep_arba_filename = 'NC Perc IIBB ARBA Aplicada.txt'
        if self.export_nc_percep_arba_data:
           self.export_nc_percep_arba_file = base64.encodestring(self.export_nc_percep_arba_data.encode('ISO-8859-1'))
        self.export_retenc_arba_filename = 'Retenc ARBA Aplicada.txt'
        if self.export_retenc_arba_data:
           self.export_retenc_arba_file = base64.encodestring(self.export_retenc_arba_data.encode('ISO-8859-1'))

    # ---------------------------------------------------------
    # HELPERS
    # ---------------------------------------------------------
    def _format_cuit_arba_percepciones(self, vat):
        """ARBA layout común: 99-99999999-9"""
        if not vat:
            raise ValidationError(_("Falta CUIT/CUIL."))
        digits = re.sub(r'[^0-9]', '', vat or '')
        if len(digits) != 11:
            raise ValidationError(_("El CUIT '%s' no tiene 11 dígitos.") % (vat,))
        return '%s-%s-%s' % (digits[:2], digits[2:10], digits[10:11])

    def _get_arba_operation_type_percepciones(self, line):
        """
        ARBA pide:
        A = Alta
        B = Baja
        M = Modificación

        Base simple: todo exportado normal -> A
        """
        return 'A'

    def _get_alicuota_arba_percepciones(self, tax, partner, date):
        tag_id = self.env['account.account.tag'].search([('name', '=', 'Ret/Perc IIBB ARBA')], limit=1)
        if not tag_id:
            raise UserError(_("No se encontró el tag 'Ret/Perc IIBB ARBA'. Crealo primero en Contabilidad > Configuración > Etiquetas."))
        alicuot_line = self.env['res.partner.arba_alicuot'].search([
            ('partner_id', '=', partner.id),
            ('tag_id', '=', tag_id.id),
            ('from_date', '<=', date),
            ('to_date', '>=', date),
        ], order='from_date desc', limit=1)
        if not alicuot_line:
            #raise ValidationError(_(
            #    'No hay alícuota configurada para el Cliente/Proveedor "%s" con el impuesto "%s".'
            #) % (partner.display_name, tax.display_name))
            return False

        # percepción vs retención
        if tax.type_tax_use in ['sale', 'purchase']:
            return alicuot_line.alicuota_percepcion
        return alicuot_line.alicuota_retencion

    def _get_alicuota_usada_en_factura(self, base_amount, importe):
        base = abs(float_round(base_amount or 0.0, precision_digits=2))
        imp = abs(float_round(importe or 0.0, precision_digits=2))

        if not base:
            return 0.0

        return float_round((imp / base) * 100.0, precision_digits=2)

    def _get_arba_tipo_comp_y_letra_percepciones(self, move):
        """
        Devuelve:
        tipo_comp ARBA: F/E/C/H/D/I/R
        letra: A/B/C o ' '
        """
        doc = move.l10n_latam_document_type_id
        if not doc:
            raise ValidationError(_("El asiento %s no tiene tipo de documento.") % move.display_name)

        name = (doc.name or '').upper().strip()
        prefix = (doc.doc_code_prefix or '').upper().strip()
        internal_type = doc.internal_type
        letter = (doc.l10n_ar_letter or ' ').strip() or ' '

        # En la versión base de ARBA común, trabajamos sólo con A/B/C o blanco
        if letter not in ['A', 'B', 'C', 'E']:
            # para M, E, I, etc. mejor bloquear hasta definir regla
            raise ValidationError(_(
                'El comprobante "%s" tiene letra "%s" y no está contemplado en la exportación ARBA común.'
            ) % (doc.display_name, letter))
        
        # FACTURA DE EXPORTACION
        if letter == 'E':
            letter = 'A'
            return 'F', letter

        # FACTURAS
        if internal_type == 'invoice':
            # Factura de crédito electrónica MiPyME
            if 'FCE' in prefix or 'ELECTRONICA' in name:
                return 'E', letter

            # Factura común
            if 'FACTURA' in name:
                return 'F', letter

            # Recibo
            if 'RECIBO' in name:
                return 'R', letter

        # NOTAS DE CREDITO
        elif internal_type == 'credit_note':
            if 'NCE' in prefix or 'ELECTRONICA' in name:
                return 'H', letter
            return 'C', letter

        # NOTAS DE DEBITO
        elif internal_type == 'debit_note':
            if 'NDE' in prefix or 'ELECTRONICA' in name:
                return 'I', letter
            return 'D', letter

        raise ValidationError(_(
            'No se pudo mapear el tipo de documento "%s" al tipo de comprobante ARBA.'
        ) % doc.display_name)        

    def _split_arba_document_number_percepciones(self, move):
        raw = move.l10n_latam_document_number or ''
        nums = re.findall(r'\d+', raw)

        if len(nums) >= 2:
            sucursal = str(int(nums[-2])).zfill(5)
            emision = str(int(nums[-1])).zfill(8)
            return sucursal, emision

        raise ValidationError(_(
            'No se pudo separar sucursal y emisión del comprobante "%s" (%s).'
        ) % (move.display_name, raw))

    def _format_date_arba(self, date_value):
        if not date_value:
            raise ValidationError(_("Falta una fecha requerida para ARBA."))
        return fields.Date.to_date(date_value).strftime('%d/%m/%Y')

    def _format_cuit_arba(self, vat):
        """ARBA layout común: 99999999999"""
        if not vat:
            raise ValidationError(_("Falta CUIT/CUIL."))
        digits = re.sub(r'[^0-9]', '', vat or '')
        if len(digits) != 11:
            raise ValidationError(_("El CUIT '%s' no tiene 11 dígitos.") % (vat,))
        return digits

    def _split_arba_document_number(self, move):
        """ARBA layout común: separamos los últimos 2 grupos de números como sucursal y emisión, el resto se ignora."""
        raw = move.l10n_latam_document_number or ''
        nums = re.findall(r'\d+', raw)

        if len(nums) >= 2:
            sucursal = str(int(nums[-2])).zfill(5) # 5 dígitos para sucursal
            emision = str(int(nums[-1])).zfill(20) # 20 dígitos para número de emisión
            return sucursal, emision

        raise ValidationError(_(
            'No se pudo separar sucursal y emisión del comprobante "%s" (%s).'
        ) % (move.display_name, raw))

    def _format_amount_arba(self, amount, total_len, decimals=2, signed=False):
        """
        Devuelve importe con separador decimal y largo fijo.
        Ej:
          total_len=14 -> 99999999999.99
          total_len=13 -> 9999999999.99
        Si signed=True y es negativo, el signo ocupa la 1ra posición.
        """
        if amount is None:
            amount = 0.0

        amount = float_round(amount, precision_digits=decimals)
        negative = amount < 0
        abs_amt = abs(amount)

        fmt = f"{{:0{total_len}.{decimals}f}}"
        txt = fmt.format(abs_amt)

        if len(txt) > total_len:
            raise ValidationError(_("El importe %s excede el largo permitido (%s).") % (amount, total_len))

        if negative:
            if not signed:
                raise ValidationError(_("El importe %s no puede ser negativo para este diseño ARBA.") % amount)
            txt = '-' + txt[1:]
        return txt

    def _get_alicuota_arba(self, tax, partner, date):
        tag_id = self.env['account.account.tag'].search([('name', '=', 'Ret/Perc IIBB ARBA')], limit=1)
        if not tag_id:
            raise UserError(_("No se encontró el tag 'Ret/Perc IIBB ARBA'. Crealo primero en Contabilidad > Configuración > Etiquetas."))
        alicuot_line = self.env['res.partner.arba_alicuot'].search([
            ('partner_id', '=', partner.id),
            ('tag_id', '=', tag_id.id),
            ('from_date', '<=', date), #ejemplo
            ('to_date', '>=', date), #ejemplo si 
        ], order='from_date desc', limit=1)

        if not alicuot_line:
            return False
            #raise ValidationError(_(
            #    'No hay alícuota configurada para el Cliente/Proveedor "%s" con el impuesto "%s".'
            #) % (partner.display_name, tax.display_name))

        # percepción vs retención
        if tax.type_tax_use in ['sale', 'purchase']:
            return alicuot_line.alicuota_percepcion
        return alicuot_line.alicuota_retencion

    # ---------------------------------------------------------
    # LAYOUTS ARBA
    # ---------------------------------------------------------

    def _build_arba_data(self, line, retencion=False):
        """
        A-122R - Layout común ARBA para percepciones y retenciones (excepto actividades 29, 7 quincenal y 17 bancos)
        1-20  Nro Transaccion Agente
        21-31 Cuit Contribuyente Retenido
        32-36 Sucursal
        37-46 Fecha de Operacion
        47-51 Alicuota
        52-67 Base Imponible
        """
        move = line.move_id
        partner = line.partner_id
        tax = line.tax_line_id

        if not partner:
            raise ValidationError(_("La línea %s no tiene Cliente/Proveedor.") % line.display_name)
        if not tax:
            raise ValidationError(_("La línea %s no tiene impuesto.") % line.display_name)
        if not move.l10n_latam_document_number:
            raise ValidationError(_("El comprobante %s no tiene número.") % move.display_name)
        cuit = self._format_cuit_arba(partner.vat)
        fecha = self._format_date_arba(line.date)
        sucursal, nro_transaccion_agente = self._split_arba_document_number(move)
        #BASE DE PAGO
        base_amount = move.payment_id.withholdable_base_amount if move.payment_id else 0.00
        base_amount = float_round(base_amount, precision_digits=2)
        importe_retencion = abs(line.balance)
        alicuota = self._get_alicuota_usada_en_factura(base_amount, importe_retencion)
        content = ''
        content += nro_transaccion_agente
        content += cuit
        content += sucursal
        content += fecha
        content += self._format_amount_arba(alicuota, 5, 2, signed=False)      # 5
        content += self._format_amount_arba(base_amount, 16, 2, signed=True)   # 16        
        return content + '\r\n'


    # ---------------------------------------------------------
    # PROCESO
    # ---------------------------------------------------------

    def compute_arba_data(self):
        self.ensure_one()

        ret_lines_txt = ''
        per_lines_txt = ''
        nc_per_lines_txt = ''
        exported_ids = []

        # Ajustá estas cuentas a tus cuentas reales
        move_lines_per = self.env['account.move.line'].search([
            ('parent_state', '=', 'posted'),
            ('account_id.code', '=', '2.1.3.02.060'),
            ('company_id', '=', self.company_id.id),
            ('date', '>=', self.date_from),
            ('date', '<=', self.date_to),
        ])

        move_lines_ret = self.env['account.move.line'].search([
            ('parent_state', '=', 'posted'),
            ('account_id.code', '=', '2.1.3.02.050'),
            ('company_id', '=', self.company_id.id),
            ('date', '>=', self.date_from),
            ('date', '<=', self.date_to),
        ])

        for line in move_lines_per.sorted(lambda l: (l.date, l.id)):
            if not line.partner_id:
                continue
            per_lines_txt += self._build_arba_data_percepciones(line) 
            exported_ids.append(line.id)

        for line in move_lines_ret.sorted(lambda l: (l.date, l.id)):
            if not line.partner_id:
                continue
            ret_lines_txt += self._build_arba_data(line, retencion=True)
            exported_ids.append(line.id)

        self.write({
            'export_percep_arba_data': per_lines_txt,
            'export_nc_percep_arba_data': nc_per_lines_txt,
            'export_retenc_arba_data': ret_lines_txt,
            'move_lines_ids_txt': [(6, 0, exported_ids)],
        })  

        company_vat = self.company_id.vat
        fecha_año=self.date_from.strftime('%Y')
        fecha_mes=self.date_from.strftime('%m')
        if self.date_to.day <= 15:
            quincena='1'
        elif self.date_from.day > 15 and self.date_to.day <= 31:
            quincena='2'
        else:
            quincena='0'
        
        if self.company_id.id == 2: #SEBIGUS
            sigla_company='S'
        elif self.company_id.id == 3: #BECHAR
            sigla_company='B'
        elif self.company_id.id == 4: #FUNTOYS
            sigla_company='F'
            
        numero_correlativo= self.numero_correlativo
        #colocar el numero correlarivo con 4 caracteres, ej: 0001, 0002, etc.
        numero_correlativo = str(numero_correlativo).zfill(4)
        export_archive_arba_zip_filename = f'ER-{company_vat}-{fecha_año}{fecha_mes}{quincena}-LOTP{sigla_company}{numero_correlativo}'
        export_archive_arba_ret_zip_filename = f'ER-{company_vat}-{fecha_año}{fecha_mes}{quincena}-LOTR{sigla_company}{numero_correlativo}'
        
        
        #ZIP DE PERCEPCIONES
        zip_buffer_percepciones = io.BytesIO()
        with zipfile.ZipFile(zip_buffer_percepciones, 'w') as zip_file:
            if per_lines_txt:
                zip_file.writestr(f'{export_archive_arba_zip_filename}.txt', per_lines_txt.encode('ISO-8859-1'))
        #ZIP DE RETENCIONES
        zip_buffer_retenciones = io.BytesIO()
        with zipfile.ZipFile(zip_buffer_retenciones, 'w') as zip_file:
            if ret_lines_txt:
                zip_file.writestr(f'{export_archive_arba_ret_zip_filename}.txt', ret_lines_txt.encode('ISO-8859-1'))
                

        self.write({
            'export_archive_arba_zip': base64.b64encode(zip_buffer_percepciones.getvalue()),
            'export_archive_arba_zip_filename': f'{export_archive_arba_zip_filename}.zip',
            'export_archive_arba_ret_zip': base64.b64encode(zip_buffer_retenciones.getvalue()),
            'export_archive_arba_ret_zip_filename': f'{export_archive_arba_ret_zip_filename}.zip',
            'numero_correlativo': self.numero_correlativo + 1,
        })
        self.export_archive_arba_zip = base64.b64encode(zip_buffer_percepciones.getvalue())
        self.export_archive_arba_ret_zip = base64.b64encode(zip_buffer_retenciones.getvalue())
        

    def set_done(self):
        self.state = 'done'

    def set_draft(self):
        self.state = 'draft'


    def _build_arba_data_percepciones(self, line):
        """
        1.1 Percepciones (excepto act. 29, 7 quincenal y 17 bancos)
        Posiciones:
        1-13  CUIT
        14-23 Fecha percepción
        24    Tipo comp.
        25    Letra
        26-30 Sucursal
        31-38 Emisión
        39-52 Monto imponible
        53-57 Alícuota
        58-70 Importe percepción
        71    Tipo operación
        """
        move = line.move_id
        partner = line.partner_id
        tax = line.tax_line_id

        if not partner:
            raise ValidationError(_("La línea %s no tiene partner.") % line.display_name)
        if not tax:
            raise ValidationError(_("La línea %s no tiene tax_line_id.") % line.display_name)
        if not move.l10n_latam_document_number:
            raise ValidationError(_("El comprobante %s no tiene número.") % move.display_name)

        cuit = self._format_cuit_arba_percepciones(partner.vat)
        fecha = self._format_date_arba(line.date)
        tipo_comp, letra = self._get_arba_tipo_comp_y_letra_percepciones(move)
        sucursal, emision = self._split_arba_document_number_percepciones(move)
        base_amount = float_round(line.tax_base_amount or 0.0, precision_digits=2)

        # Importe realmente contabilizado en la factura
        importe = float_round(-line.balance, precision_digits=2)

        # Alícuota realmente usada en la factura
        alicuota = self._get_alicuota_usada_en_factura(base_amount, importe)
        # Nota de crédito: base e importe negativos
        if move.l10n_latam_document_type_id.internal_type == 'credit_note':
            base_amount = -abs(base_amount)
            importe = -abs(importe)
        else:
            base_amount = abs(base_amount)
            importe = abs(importe)

        tipo_operacion = self._get_arba_operation_type_percepciones(line)

        content = ''
        content += cuit
        content += fecha
        content += tipo_comp
        content += letra
        content += sucursal
        content += emision
        content += self._format_amount_arba(base_amount, 14, 2, signed=True)   # 14
        content += self._format_amount_arba(alicuota, 5, 2, signed=False)      # 5
        content += self._format_amount_arba(importe, 13, 2, signed=True)       # 13
        content += tipo_operacion

        if len(content) != 71:
            raise ValidationError(_("La línea ARBA Percepción 1.1 quedó con largo %s y debe ser 71.") % len(content))

        return content + '\r\n'

        

        
        
        
        
        
        
        
        
        
        
        
        
        
