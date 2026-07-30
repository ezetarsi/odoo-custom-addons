from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
import base64, math, re, unicodedata
from io import BytesIO
from datetime import datetime, date
from openpyxl import load_workbook
import logging

_logger = logging.getLogger(__name__)

class WmsSplitTransferTaskWizard(models.TransientModel):
    _name = "wms.split.transfer.task.wizard"
    _description = "Wizard para dividir tareas de transferencia"

    wms_transfer_id = fields.Many2one("wms.transfer", string="Tarea de Transferencia a dividir", required=True)
    type = fields.Selection(
        [
            ('manual', 'Dividir de forma Manual'), 
            ('automatic', 'Dividir de forma Automática')
        ],
        string="Formas de Dividir",
        default='automatic',
        required=True
    )
    archive = fields.Binary(
        string="Archivo Excel",
        help="Archivo Excel con las cantidades a dividir por línea. Solo se utiliza si se selecciona la opción de dividir de forma automática."
    )
    selected_transfer_line_ids = fields.Many2many("wms.transfer.line", string="Líneas a dividir")
    wms_slip_line_ids = fields.One2many("wms.split.transfer.task.line.wizard", "wizard_id", string="Líneas de la tarea")
    total_qty_bultos = fields.Float(string="T. Bultos Demandados", compute="_compute_total_qty_bultos")


    @api.depends('wms_slip_line_ids', 'wms_slip_line_ids.qty_slip', 'wms_slip_line_ids.uxb')
    def _compute_total_qty_bultos(self):
        for wizard in self:
            total_bultos = 0
            for line in wizard.wms_slip_line_ids:
                if line.uxb and line.qty_slip:
                    total_bultos += line.qty_slip / line.uxb
            wizard.total_qty_bultos = total_bultos

    @api.onchange('wms_transfer_id')
    def _onchange_wms_transfer_id(self):
        self.selected_transfer_line_ids = [(5, 0, 0)]
        self.wms_slip_line_ids = [(5, 0, 0)]

    def _smart_qty_to_prepare(self, line):
        """
        Calcula cuánto mandar a tarea según el porcentaje disponible.
        Ejemplo:
        qty_pending = 100
        available_percent = 25
        resultado = 25
        """
        self.ensure_one()
        qty_pending = int(line.qty_pending or 0)
        available_percent = line.available_percent or 0.0

        if qty_pending <= 0:
            return 0

        if available_percent >= 100:
            return qty_pending

        qty = int(math.floor(qty_pending * available_percent / 100.0))
        if qty <= 0:
            return 0
        return min(int(qty), qty_pending)

    @api.onchange('selected_transfer_line_ids')
    def _onchange_selected_transfer_line_ids(self):
        for wizard in self:
            # borrar líneas no seleccionadas
            new_lines = []
            existing_map = {
                line.wms_transfer_line_id.id: line
                for line in wizard.wms_slip_line_ids
                if line.wms_transfer_line_id
            }
            for transfer_line in wizard.selected_transfer_line_ids:
                if transfer_line.id in existing_map:
                    # mantener la línea existente para no perder qty_slip cargado
                    new_lines.append((1, existing_map[transfer_line.id].id, {}))
                else:
                    # crear nueva línea del wizard
                    new_lines.append((0, 0, {
                        'wms_transfer_line_id': transfer_line.id,
                        'qty_slip': self._smart_qty_to_prepare(transfer_line),  # por defecto se propone dividir del pendiente
                    }))

            wizard.wms_slip_line_ids = [(5, 0, 0)] + new_lines
            
    def _normalize_header(self, value):
        value = value or ''
        value = str(value).strip().lower()
        value = unicodedata.normalize('NFKD', value).encode('ascii', 'ignore').decode('ascii')
        value = re.sub(r'[^a-z0-9_]+', '_', value)
        return value.strip('_')

    def _to_int_qty(self, value, product_code):
        if value in (None, '', False):
            raise UserError(_("La cantidad está vacía para el producto %s.") % product_code)

        try:
            qty = int(float(value))
        except Exception:
            raise UserError(_("La cantidad '%s' no es válida para el producto %s.") % (value, product_code))

        if qty <= 0:
            raise UserError(_("Debe ingresar una cantidad mayor a cero para el producto %s.") % product_code)

        return qty

    def _read_excel_rows(self):
        if not self.archive:
            raise UserError(_("Debe cargar un archivo Excel."))

        try:
            content = base64.b64decode(self.archive)
            wb = load_workbook(filename=BytesIO(content), data_only=True)
        except Exception as e:
            raise UserError(_("No se pudo leer el archivo Excel: %s") % str(e))

        ws = wb.active

        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            raise UserError(_("El archivo Excel está vacío."))

        header_row = rows[0]
        headers = [self._normalize_header(col) for col in header_row]

        header_map = {}
        for idx, header in enumerate(headers):
            if header:
                header_map[header] = idx

        product_idx = None
        qty_idx = None

        # soporta Producto/Cantidad
        if 'producto' in header_map:
            product_idx = header_map['producto']
        elif 'default_code' in header_map:
            product_idx = header_map['default_code']

        if 'cantidad' in header_map:
            qty_idx = header_map['cantidad']
        elif 'qty_slip' in header_map:
            qty_idx = header_map['qty_slip']

        if product_idx is None or qty_idx is None:
            raise UserError(_(
                "El archivo Excel debe contener las columnas "
                "'Producto' y 'Cantidad' o 'default_code' y 'qty_slip'."
            ))

        data = []
        for line_no, row in enumerate(rows[1:], start=2):
            if not row:
                continue

            product_code = row[product_idx] if product_idx < len(row) else None
            qty_value = row[qty_idx] if qty_idx < len(row) else None

            if product_code in (None, '', False) and qty_value in (None, '', False):
                continue

            if product_code in (None, '', False):
                raise UserError(_("Falta el código de producto en la fila %s.") % line_no)

            product_code = str(product_code).strip()
            qty_slip = self._to_int_qty(qty_value, product_code)

            data.append({
                'default_code': product_code,
                'qty_slip': qty_slip,
                'line_no': line_no,
            })

        if not data:
            raise UserError(_("El archivo Excel no contiene líneas válidas para importar."))

        return data
    
    
    def action_slip_dividir(self):
        self.ensure_one()

        if not self.wms_transfer_id:
            raise UserError(_("Debe seleccionar una tarea de transferencia para dividir."))

        if self.type == 'automatic' and not self.archive:
            raise UserError(_("Debe cargar un archivo Excel para dividir de forma automática."))

        if self.type == 'manual':
            if not self.wms_slip_line_ids:
                raise UserError(_("Debe seleccionar al menos una línea para dividir."))

            for line in self.wms_slip_line_ids:
                if not line.wms_transfer_line_id:
                    raise UserError(_("Debe seleccionar una línea válida."))

                if line.qty_slip <= 0:
                    raise UserError(_(
                        "Debe ingresar una cantidad mayor a cero para el producto %s."
                    ) % line.product_id.default_code)

                if line.qty_slip > line.qty_pending:
                    raise UserError(_(
                        "La cantidad a dividir no puede ser mayor que la demanda inicial para el producto %s."
                    ) % line.product_id.default_code)

            vals = {
                'transfer_id': self.wms_transfer_id.id,
                'type': 'reception' if self.wms_transfer_id.operation_type == 'incoming' else 'preparation', 
                'invoicing_type': self.wms_transfer_id.sale_type,
                'state_preparation': 'pending',
                'digip_state': 'no',
                'partner_id': self.wms_transfer_id.partner_id.id,
                'partner_address_id': self.wms_transfer_id.partner_address_id.id,
                'company_id': self.wms_transfer_id.company_id.id,
            }
            task_id = self.env['wms.task'].create(vals)

            for line in self.wms_slip_line_ids:
                self.env['wms.task.line'].create({
                    'task_id': task_id.id,
                    'transfer_line_id': line.wms_transfer_line_id.id,
                    'sale_line_id': line.wms_transfer_line_id.sale_line_id.id,
                    'purchase_line_id': line.wms_transfer_line_id.purchase_line_id.id,
                    'product_id': line.wms_transfer_line_id.product_id.id,
                    'uxb': line.wms_transfer_line_id.uxb,
                    'quantity': line.qty_slip,
                })
            if self.wms_transfer_id.operation_type != 'incoming':
                task_id.calculate_bultos_demand()
                self.wms_transfer_id.update_availability()
            self.wms_transfer_id.action_update_wms_transfer_lines()

            return {
                'name': _('Tarea de Transferencia Dividida'),
                'type': 'ir.actions.act_window',
                'res_model': 'wms.task',
                'view_mode': 'form',
                'res_id': task_id.id,
            }

        else:
            excel_lines = self._read_excel_rows()

            vals = {
                'transfer_id': self.wms_transfer_id.id,
                'type': 'preparation',
                'invoicing_type': self.wms_transfer_id.sale_type,
                'state_preparation': 'pending',
                'digip_state': 'no',
                'partner_id': self.wms_transfer_id.partner_id.id,
                'partner_address_id': self.wms_transfer_id.partner_address_id.id,
                'company_id': self.wms_transfer_id.company_id.id,
            }
            task_id = self.env['wms.task'].create(vals)

            for item in excel_lines:
                default_code = item['default_code']
                qty_slip = item['qty_slip']
                line_no = item['line_no']

                transfer_lines = self.wms_transfer_id.line_ids.filtered(
                    lambda l: (l.product_id.default_code or '').strip() == default_code
                )

                if not transfer_lines:
                    raise UserError(_(
                        "No se encontró la línea de transferencia para el producto con código %s (fila %s)."
                    ) % (default_code, line_no))

                if len(transfer_lines) > 1:
                    raise UserError(_(
                        "Hay más de una línea de transferencia para el producto con código %s (fila %s)."
                    ) % (default_code, line_no))

                transfer_line = transfer_lines[0]


                if qty_slip <= 0:
                    raise UserError(_(
                        "Debe ingresar una cantidad mayor a cero para el producto %s."
                    ) % transfer_line.product_id.default_code)

                if qty_slip > transfer_line.qty_pending:
                    raise UserError(_(
                        "La cantidad a dividir no puede ser mayor que la cantidad pendiente para el producto %s (fila %s)."
                    ) % (default_code, line_no))

                self.env['wms.task.line'].create({
                    'task_id': task_id.id,
                    'transfer_line_id': transfer_line.id,
                    'sale_line_id': transfer_line.sale_line_id.id,
                    'product_id': transfer_line.product_id.id,
                    'quantity': qty_slip,
                    'uxb': transfer_line.uxb,
                })

            task_id.calculate_bultos_demand()
            self.wms_transfer_id.action_update_wms_transfer_lines()

            return {
                'name': _('Tarea de Transferencia Dividida'),
                'type': 'ir.actions.act_window',
                'res_model': 'wms.task',
                'view_mode': 'form',
                'res_id': task_id.id,
            }
            
            

class WmsSplitTransferTaskLineWizard(models.TransientModel):
    _name = "wms.split.transfer.task.line.wizard"
    _description = "Líneas del wizard para dividir tareas de transferencia"

    wizard_id = fields.Many2one("wms.split.transfer.task.wizard", string="Wizard", required=True, ondelete="cascade")
    wms_transfer_line_id = fields.Many2one("wms.transfer.line", string="Línea origen", required=True)
    product_id = fields.Many2one("product.product", string="Producto", related="wms_transfer_line_id.product_id", store=True)
    qty_demand = fields.Integer(string="Demanda", related="wms_transfer_line_id.qty_demand", store=True)
    qty_pending = fields.Integer(string="Pendiente", related="wms_transfer_line_id.qty_pending", store=True)
    uxb = fields.Integer(string="UxB", related="wms_transfer_line_id.uxb", store=True)
    bultos = fields.Float(string="Bultos", related="wms_transfer_line_id.bultos", store=True)
    qty_slip = fields.Integer(string="Cantidad a dividir")
    bultos_slip = fields.Float(string="Bultos a dividir", store=True)

    
    @api.onchange('qty_slip')
    def _onchange_qty_slip(self):
        for line in self:
            if line.qty_slip < 0:
                raise ValidationError(_("La cantidad a dividir no puede ser negativa para el producto %s.") % line.product_id.default_code)
            elif line.qty_slip > line.qty_pending:
                raise ValidationError(_("La cantidad a dividir no puede ser mayor que la cantidad pendiente para el producto %s.") % line.product_id.default_code)
                