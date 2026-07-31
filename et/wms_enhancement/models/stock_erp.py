from odoo import models, fields, api, _
from odoo.http import request, content_disposition
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from io import BytesIO
from datetime import datetime
from odoo.exceptions import UserError, AccessError
import logging
import math
import requests
from itertools import groupby
from datetime import timedelta

_logger = logging.getLogger(__name__)

#LA TAREA ESTÁ EN PODER DE DIGIP Y TODAVÍA NO VOLVIÓ
DIGIP_IN_PROGRESS_STATES = ('sent', 'pending', 'preparation')
#ESTADOS DE TAREA QUE NO CUENTAN PARA NADA
TASK_INACTIVE_STATES = ('cancel', 'undone')
#TIPOS DE TAREA DE COMPRA: NO CONSUMEN STOCK, NO SE ENVÍAN A PREPARAR
TASK_PURCHASE_TYPES = ('reception', 'purchase_china')


class StockERP(models.Model):
    _inherit = 'stock.erp'
    
    product_moves_ids = fields.One2many(comodel_name="product.moves", inverse_name="stock_erp_id", string="Movimientos de Productos")
    season = fields.Selection(string='Temporada', selection=[
        ('t_nino_2026', 'Temporada Niño 2026'),
        ('t_nav_2026', 'Temporada Navidad 2026'),
    ], required=True, default='t_nino_2026', help='Seleccionar la temporada para el reporte')  
    
    date_start = fields.Datetime(string="Fecha de Inicio", default=fields.Datetime.now, required=True, help='Fecha de inicio para el reporte')
    date_end = fields.Datetime(string="Fecha de Fin", default=fields.Datetime.now, required=True, help='Fecha de fin para el reporte')
    qty_incoming = fields.Float(string="Cantidad Ingresadas", compute="_compute_qty_incoming")
    qty_delivered = fields.Float(string="Cantidad Entregadas", compute="_compute_qty_delivered")
    qty_internal = fields.Float(string="Cantidad Internas", compute="_compute_qty_internal")
    
    @api.depends('product_moves_ids')
    def _compute_qty_incoming(self):
        for record in self:
            if record.date_start and record.date_end:
                record.qty_incoming = sum(move.quantity for move in record.product_moves_ids if move.type == 'income' and record.date_start <= move.date <= record.date_end)
            else:
                record.qty_incoming = 0

    @api.depends('product_moves_ids')
    def _compute_qty_delivered(self):
        for record in self:
            if record.date_start and record.date_end:
                record.qty_delivered = sum(move.quantity for move in record.product_moves_ids if move.type == 'delivery' and record.date_start <= move.date <= record.date_end)
            else:
                record.qty_delivered = 0

    @api.depends('product_moves_ids')
    def _compute_qty_internal(self):
        for record in self:
            if record.date_start and record.date_end:
                record.qty_internal = sum(move.quantity for move in record.product_moves_ids if move.type == 'internal' and record.date_start <= move.date <= record.date_end)
            else:
                record.qty_internal = 0

    def action_update_comprometido(self):
        return

    def recompute_enviado_digip(self):
        """
        Recalcula 'Enviado a Digip' desde las líneas de tarea en vez de acumular.

        Solo cuenta lo que está en poder de Digip y todavía no volvió, así que
        recibir, cancelar, deshacer, anular el envío o borrar la línea lo
        devuelven solos, sin necesidad de restar a mano en cada caso.

        Si se enviaron 100 y se recibieron 80, los 100 salen de acá completos
        (la tarea deja de estar en curso) y los 80 los descuenta consume_stock
        de fisico_unidades. Si no se recibió nada, salen los 100 y el físico
        queda intacto.
        """
        if not self:
            return

        products = self.mapped('product_id')
        if not products:
            return

        data = self.env['wms.task.line'].read_group(
            domain=[
                ('product_id', 'in', products.ids),
                ('task_id.digip_state', 'in', list(DIGIP_IN_PROGRESS_STATES)),
                ('task_id.state_preparation', 'not in', list(TASK_INACTIVE_STATES)),
                ('task_id.type', 'not in', list(TASK_PURCHASE_TYPES)),
            ],
            fields=['product_id', 'quantity:sum'],
            groupby=['product_id'],
            lazy=False,
        )
        qty_by_product = {
            row['product_id'][0]: row.get('quantity', 0) or 0
            for row in data if row.get('product_id')
        }

        for record in self:
            qty = qty_by_product.get(record.product_id.id, 0)
            if record.enviado_digip_unidades != qty:
                record.enviado_digip_unidades = qty

    @api.model
    def recompute_enviado_digip_by_products(self, products):
        """Punto de entrada desde las tareas: recalcula el stock de esos productos."""
        if not products:
            return
        self.search([('product_id', 'in', products.ids)]).recompute_enviado_digip()

    def recompute_task_ids(self):
        """
        Rearma el vínculo tarea <-> movimiento de todas las líneas de este stock.
        Deja afuera las tareas canceladas o deshechas.
        """
        moves = self.mapped('move_lines')
        if moves:
            moves.recompute_task_ids()
    
    @api.onchange('season')
    def _onchange_season(self):
        if self.season == 't_nino_2026':
            self.date_start = datetime(2026, 3, 1)
            self.date_end = datetime(2026, 9, 30)
        elif self.season == 't_nav_2026':
            self.date_start = datetime(2026, 10, 1)
            self.date_end = datetime(2027, 2, 28)

    def action_open_wizard_update_stock_erp(self):
        return {
            'name': _('Ajuste de Stock ERP'),
            'type': 'ir.actions.act_window',
            'res_model': 'stock.erp.update.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_stock_erp_id': self.id,
                'default_qty_fisica': self.fisico_unidades,
                'default_date': fields.Date.context_today(self),
            },
        }

class StockMovesERPInherit(models.Model):
    _inherit = 'stock.moves.erp'

    origin = fields.Char(string="Pedido", compute="_compute_origin", store=True)
    preselection_id = fields.Many2one('wms.preselection')
    preselection_line_id = fields.Many2one('wms.preselection.line')
    task_id = fields.Many2one(string="Tarea", comodel_name="wms.task")
    task_ids = fields.Many2many(string="Tareas", comodel_name="wms.task", store=True)

    digip = fields.Selection(
        selection_add=[
            ('partial', 'Parcial'),
        ],
        ondelete={'partial': 'set default'},
        compute='_compute_digip',
        store=True,
        readonly=True,
    )

    def _get_digip_task_lines(self):
        """
        Líneas de tarea activas que corresponden a este movimiento.
        Se filtra por línea de venta o de preselección, nunca por producto solo:
        una tarea merge mezcla varias transferencias y repite el mismo producto
        en varias líneas, cada una con su sale_line_id y su transfer_line_id.
        """
        self.ensure_one()
        lines = self.task_ids.filtered(
            lambda t: t.state_preparation not in TASK_INACTIVE_STATES
        ).mapped('task_line_ids')

        if self.sale_line_id:
            return lines.filtered(lambda l: l.sale_line_id == self.sale_line_id)
        if self.preselection_line_id:
            return lines.filtered(lambda l: l.preselection_line_id == self.preselection_line_id)
        return lines.filtered(lambda l: l.product_id == self.product_id)

    def _get_task_lines_for_move(self):
        """
        Todas las líneas de tarea vivas de este movimiento.
        Se busca directo y no por task_ids porque ese m2m solo se llena al
        enviar a Digip, y acá hacen falta también las que nunca se enviaron.
        """
        self.ensure_one()
        domain = [
            ('task_id', '!=', False),
            ('task_id.state_preparation', 'not in', list(TASK_INACTIVE_STATES)),
            ('product_id', '=', self.product_id.id),
        ]
        if self.sale_line_id:
            domain += [('sale_line_id', '=', self.sale_line_id.id)]
        elif self.preselection_line_id:
            domain += [('preselection_line_id', '=', self.preselection_line_id.id)]
        else:
            return self.env['wms.task.line']

        return self.env['wms.task.line'].search(domain)

    def recompute_task_ids(self):
        """
        Rearma el vínculo con las tareas desde las líneas de tarea.
        Hace falta para el histórico, donde task_ids solo se llenaba al enviar
        a Digip y por eso quedó incompleto.
        """
        for record in self:
            tasks = record._get_task_lines_for_move().mapped('task_id')
            record.task_ids = [(6, 0, tasks.ids)]

    @api.depends(
        'quantity',
        'quantity_compromising',
        'sale_line_id',
        'preselection_line_id',
        'product_id',
        'task_ids',
        'task_ids.digip_state',
        'task_ids.state_preparation',
        'task_ids.task_line_ids.quantity',
        'task_ids.task_line_ids.quantity_picked',
        'task_ids.task_line_ids.sale_line_id',
        'task_ids.task_line_ids.preselection_line_id',
        'task_ids.task_line_ids.product_id',
    )
    def _compute_digip(self):
        """
        Solo informa si lo que queda comprometido está enviado a Digip o no.

        Lo ya recibido no participa: consume_stock lo pasa a quantity_delivered
        y lo descuenta de quantity_compromising, y al mismo tiempo la tarea sale
        de los estados en curso. Baja de los dos lados de la comparación, así que
        el ciclo cierra solo:
          - enviada        -> suma a qty_sent
          - recibida       -> sale de qty_sent y baja quantity_compromising
          - cancelada      -> la tarea deja de contar por state_preparation
          - deshecha       -> idem
          - envío anulado  -> digip_state vuelve a 'no' y deja de sumar
        """
        for record in self:
            pending = record.quantity_compromising or 0
            if pending <= 0:
                #No queda nada comprometido: no hay nada pendiente de enviar.
                record.digip = 'no'
                continue

            qty_sent = sum(
                line.quantity for line in record._get_digip_task_lines()
                if line.task_id.digip_state in DIGIP_IN_PROGRESS_STATES
            )

            if qty_sent <= 0:
                record.digip = 'no'
            elif qty_sent >= pending:
                record.digip = 'sent'
            else:
                record.digip = 'partial'

    @api.depends('sale_id', 'preselection_id')
    def _compute_origin(self):
        for record in self:
            if record.sale_id:
                record.origin = record.sale_id.name
            elif record.preselection_id:
                record.origin = record.preselection_id.name
            else:
                record.origin = 'Sin origen'
                
    def _check_release_allowed(self):
        """
        No se libera lo que ya está en manos de Digip.
        Lo recibido o remitido no bloquea: esa parte ya salió de
        quantity_compromising y no es lo que se está liberando.
        """
        self.ensure_one()
        blocking = self._get_task_lines_for_move().filtered(
            lambda l: l.task_id.digip_state in DIGIP_IN_PROGRESS_STATES
        )
        if not blocking:
            return

        task_names = ', '.join(sorted(set(blocking.mapped('task_id.name'))))
        raise UserError(_(
            "No se puede liberar [%(code)s] %(prod)s porque ya hay tareas "
            "enviadas a Digip: %(tasks)s.\n\n"
            "Anulá el envío de esas tareas antes de liberar."
        ) % {
            'code': self.product_id.default_code or '',
            'prod': self.product_id.display_name,
            'tasks': task_names,
        })

    def _release_pending_task_lines(self):
        """
        Saca de las tareas lo que todavía no salió a Digip.
        Las recibidas o remitidas no se tocan.
        """
        self.ensure_one()
        lines = self._get_task_lines_for_move().filtered(
            lambda l: l.task_id.digip_state == 'no'
        )
        if not lines:
            return

        code = self.product_id.default_code or self.product_id.display_name
        for line in lines:
            task = line.task_id
            qty = line.quantity
            line.unlink()
            task.message_post(body=_(
                "Se eliminó la línea del producto [%(code)s] (%(qty)s u.) "
                "porque se liberó el stock comprometido."
            ) % {'code': code, 'qty': qty})

    def unreserve_stock(self):
        #Primero se valida todo el lote: si una sola está en Digip, no se libera nada.
        for record in self:
            record._check_release_allowed()

        for record in self:
            record._release_pending_task_lines()

        res = super().unreserve_stock()
        for record in self:
            record.update_transfer_lines_available_sql(is_available=False)
        return res
    
    def compromised_stock(self):
        res = super().compromised_stock()
        self.update_transfer_lines_available_sql(is_available=True)
        return res

    def update_transfer_line_id(self, is_available, transfer_line):
        if is_available:
            if transfer_line.sale_line_id:
                transfer_line.qty_demand = transfer_line.sale_line_id.product_uom_qty
            elif transfer_line.preselection_line_id:
                transfer_line.qty_demand = transfer_line.preselection_line_id.quantity

            transfer_line.is_available = True
        else:
            transfer_line.qty_demand = 0
            transfer_line.is_available = False
            
    def update_transfer_lines_available_sql(self, is_available=True):
        TransferLine = self.env['wms.transfer.line']
        self.flush(['sale_line_id', 'preselection_line_id'])
        sale_line_ids = list(set(
            self.filtered(lambda r: r.sale_line_id).mapped('sale_line_id').ids
        ))

        preselection_line_ids = list(set(
            self.filtered(lambda r: not r.sale_line_id and r.preselection_line_id)
                .mapped('preselection_line_id').ids
        ))

        updated_transfer_line_ids = []
        if is_available:
            if sale_line_ids:
                self.env['sale.order.line'].browse(sale_line_ids).flush(['product_uom_qty'])
                self.env.cr.execute("""
                    UPDATE wms_transfer_line wtl
                    SET qty_demand = sol.product_uom_qty,
                        is_available = TRUE,
                        write_uid = %s,
                        write_date = NOW()
                    FROM sale_order_line sol
                    WHERE sol.id = wtl.sale_line_id
                    AND wtl.sale_line_id = ANY(%s::int[])
                    RETURNING 
                        wtl.id,
                        wtl.sale_line_id,
                        wtl.qty_demand,
                        wtl.is_available,
                        sol.product_uom_qty
                """, [
                    self.env.uid,
                    sale_line_ids,
                ])
                rows = self.env.cr.fetchall()
                updated_transfer_line_ids += [row[0] for row in rows]

            if preselection_line_ids:
                self.env['wms.preselection.line'].browse(preselection_line_ids).flush(['quantity'])
                self.env.cr.execute("""
                    UPDATE wms_transfer_line wtl
                    SET qty_demand = wpl.quantity,
                        is_available = TRUE,
                        write_uid = %s,
                        write_date = NOW()
                    FROM wms_preselection_line wpl
                    WHERE wpl.id = wtl.preselection_line_id
                    AND wtl.preselection_line_id = ANY(%s::int[])
                    RETURNING 
                        wtl.id,
                        wtl.preselection_line_id,
                        wtl.qty_demand,
                        wtl.is_available,
                        wpl.quantity
                """, [
                    self.env.uid,
                    preselection_line_ids,
                ])
                rows = self.env.cr.fetchall()
                updated_transfer_line_ids += [row[0] for row in rows]

        else:
            if sale_line_ids:
                self.env.cr.execute("""
                    UPDATE wms_transfer_line wtl
                    SET qty_demand = 0,
                        is_available = FALSE,
                        write_uid = %s,
                        write_date = NOW()
                    WHERE wtl.sale_line_id = ANY(%s::int[])
                    RETURNING 
                        wtl.id,
                        wtl.sale_line_id,
                        wtl.qty_demand,
                        wtl.is_available
                """, [
                    self.env.uid,
                    sale_line_ids,
                ])
                rows = self.env.cr.fetchall()
                updated_transfer_line_ids += [row[0] for row in rows]

            if preselection_line_ids:
                self.env.cr.execute("""
                    UPDATE wms_transfer_line wtl
                    SET qty_demand = 0,
                        is_available = FALSE,
                        write_uid = %s,
                        write_date = NOW()
                    WHERE wtl.preselection_line_id = ANY(%s::int[])
                    RETURNING 
                        wtl.id,
                        wtl.preselection_line_id,
                        wtl.qty_demand,
                        wtl.is_available
                """, [
                    self.env.uid,
                    preselection_line_ids,
                ])
                rows = self.env.cr.fetchall()
                updated_transfer_line_ids += [row[0] for row in rows]

        updated_transfer_line_ids = list(set(updated_transfer_line_ids))
        if updated_transfer_line_ids:
            TransferLine.invalidate_cache([
                'qty_demand',
                'is_available',
                'write_uid',
                'write_date',
            ], updated_transfer_line_ids)
        return updated_transfer_line_ids
    
    