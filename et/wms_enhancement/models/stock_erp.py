from odoo import models, fields, api, _
from odoo.osv import expression
from collections import defaultdict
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

#ENVIADO A DIGIP Y TODAVÍA NO VOLVIÓ
DIGIP_IN_PROGRESS_STATES = ('sent', 'pending', 'preparation')
#YA VOLVIÓ DE DIGIP: SUMÓ A LA CANTIDAD ENTREGADA
DIGIP_DONE_STATES = ('received', 'remitido', 'completed')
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

    def sync_sale_line_compromised(self):
        """Sincroniza is_compromised de los movimientos hacia las líneas de venta."""
        moves = self.mapped('move_lines')
        if moves:
            moves.sync_sale_line_compromised()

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

    def action_update_transfer_id(self):
        for record in self:
            for move in record.move_lines:
                domain = []
                if move.sale_line_id:
                    domain.append(('sale_line_id', '=', move.sale_line_id.id))
                else:
                    if move.preselection_line_id:
                        domain.append(('preselection_line_id', '=', move.preselection_line_id.id))

                if not domain:
                    continue
                
                domain.append(('qty_demand', '>', 0))
                transfer_line = self.env['wms.transfer.line'].search(domain, limit=1)
                if transfer_line:
                    move.transfer_id = transfer_line.transfer_id
                else:
                    move.transfer_id = False


class StockMovesERPInherit(models.Model):
    _inherit = 'stock.moves.erp'

    origin = fields.Char(string="Pedido", compute="_compute_origin", store=True)
    preselection_id = fields.Many2one('wms.preselection')
    preselection_line_id = fields.Many2one('wms.preselection.line')
    task_id = fields.Many2one(string="Tarea", comodel_name="wms.task")
    task_ids = fields.Many2many(string="Tareas", comodel_name="wms.task", store=True)
    transfer_id = fields.Many2one(string="Transferencia", comodel_name="wms.transfer")

    digip = fields.Selection(
        selection_add=[
            ('partial', 'Parcial'),
        ],
        ondelete={'partial': 'set default'},
        compute='_compute_digip',
        store=True,
        readonly=True,
    )

    def _get_task_lines_by_move(self):
        """
        Líneas de tarea vivas de TODO el recordset, en una sola consulta.

        Se resuelve en lote a propósito: un search por registro hacía que
        recalcular el histórico fuera inviable, porque este cálculo está
        almacenado y al actualizar el módulo Odoo lo recorre entero.

        Se busca contra wms.task.line y no contra task_ids, porque si al m2m le
        falta un vínculo el resultado quedaría incompleto. El m2m es solo el
        disparador del recálculo.

        El filtro es por línea de venta o de preselección, nunca por producto
        solo: una tarea merge mezcla varias transferencias y repite el mismo
        producto en varias líneas, cada una con su sale_line_id.
        """
        TaskLine = self.env['wms.task.line']
        result = {record.id: TaskLine for record in self}

        sale_line_ids, presel_line_ids, presel_ids = set(), set(), set()
        for record in self:
            if not record.product_id:
                continue
            if record.sale_line_id:
                sale_line_ids.add(record.sale_line_id.id)
            elif record.preselection_line_id:
                presel_line_ids.add(record.preselection_line_id.id)
                if record.preselection_line_id.preselection_id:
                    presel_ids.add(record.preselection_line_id.preselection_id.id)
            elif record.preselection_id:
                presel_ids.add(record.preselection_id.id)

        anchors = []
        if sale_line_ids:
            anchors.append([('sale_line_id', 'in', list(sale_line_ids))])
        if presel_line_ids:
            anchors.append([('preselection_line_id', 'in', list(presel_line_ids))])
        if presel_ids:
            #Algunos flujos (merge, buckets) no copian preselection_line_id a la
            #línea de tarea, por eso también se acepta la preselección cabecera.
            anchors.append([('preselection_line_id.preselection_id', 'in', list(presel_ids))])

        if not anchors:
            return result

        domain = expression.AND([
            [
                ('task_id', '!=', False),
                ('task_id.state_preparation', 'not in', list(TASK_INACTIVE_STATES)),
                ('product_id', 'in', self.mapped('product_id').ids),
            ],
            expression.OR(anchors),
        ])

        by_sale = defaultdict(list)
        by_presel_line = defaultdict(list)
        by_presel = defaultdict(list)
        for line in TaskLine.search(domain):
            product_id = line.product_id.id
            if line.sale_line_id:
                by_sale[(line.sale_line_id.id, product_id)].append(line.id)
            if line.preselection_line_id:
                by_presel_line[(line.preselection_line_id.id, product_id)].append(line.id)
                header = line.preselection_line_id.preselection_id.id
                if header:
                    by_presel[(header, product_id)].append(line.id)

        for record in self:
            if not record.product_id:
                continue
            product_id = record.product_id.id
            if record.sale_line_id:
                ids = by_sale.get((record.sale_line_id.id, product_id), [])
            elif record.preselection_line_id:
                ids = by_presel_line.get((record.preselection_line_id.id, product_id), []) \
                    or by_presel.get((record.preselection_line_id.preselection_id.id, product_id), [])
            elif record.preselection_id:
                ids = by_presel.get((record.preselection_id.id, product_id), [])
            else:
                ids = []
            result[record.id] = TaskLine.browse(ids)

        return result

    def _get_task_lines_for_move(self):
        """Versión de un solo registro, para los usos puntuales."""
        self.ensure_one()
        return self._get_task_lines_by_move()[self.id]

    def _has_task_anchor(self):
        """Si no hay línea de venta ni preselección, no se puede identificar."""
        self.ensure_one()
        return bool(self.sale_line_id or self.preselection_line_id or self.preselection_id)

    @api.model
    def action_find_product_mismatch(self):
        """
        Movimientos cuyo producto ya no coincide con el de su línea de venta.

        Son los que quedaron de cambiar el producto antes de que el write lo
        propagara: tienen comprometido el producto viejo y dejaron al nuevo sin
        comprometer. Solo lista, no corrige nada.
        """
        moves = self.search([
            ('sale_line_id', '!=', False),
            ('type', '=', 'reserve'),
        ])
        mismatched = moves.filtered(
            lambda m: m.product_id != m.sale_line_id.product_id
        )

        return {
            'type': 'ir.actions.act_window',
            'name': _('Movimientos con producto desfasado'),
            'res_model': 'stock.moves.erp',
            'view_mode': 'tree,form',
            'domain': [('id', 'in', mismatched.ids)],
            'context': {'create': False},
        }

    def sync_sale_line_compromised(self):
        """
        Baja is_compromised del movimiento a la línea de venta.

        Con una excepción: cuando el movimiento se destilda porque se entregó
        todo, eso es un descompromiso de STOCK, no de la venta. La venta cumplió
        y tiene que seguir figurando como comprometida; el que libera unidades
        es stock ERP. Sin esta salvedad, cada entrega total descomprometía la
        venta.
        """
        for record in self:
            sale_line = record.sale_line_id
            if not sale_line:
                continue

            fully_delivered = (
                record.quantity > 0
                and record.quantity_delivered >= record.quantity
            )
            if not record.is_compromised and fully_delivered:
                continue

            if sale_line.is_compromised != record.is_compromised:
                sale_line.is_compromised = record.is_compromised

    @api.onchange('quantity')
    def _onchange_quantity(self):
        """Aviso inmediato en el tree, antes de guardar."""
        self.ensure_one()

        if self.quantity <= 0:
            self.quantity = self._origin.quantity
            return {'warning': {
                'title': _("Cantidad inválida"),
                'message': _(
                    "El comprometido inicial debe ser mayor a cero.\n\n"
                    "Para dejar la línea sin comprometer usá Liberar."
                ),
            }}

        lines = self._get_task_lines_for_move()
        if not lines:
            return

        blocked = lines.filtered(lambda l: l.task_id.digip_state != 'no')
        qty_blocked = sum(blocked.mapped('quantity'))
        if qty_blocked > self.quantity:
            return {'warning': {
                'title': _("Hay tareas enviadas"),
                'message': _(
                    "Hay %(qty)s unidades en tareas ya enviadas o recibidas (%(tasks)s).\n\n"
                    "No vas a poder guardar por debajo de esa cantidad: anulá el "
                    "envío de esas tareas primero."
                ) % {
                    'qty': qty_blocked,
                    'tasks': ', '.join(sorted(set(blocked.mapped('task_id.name')))),
                },
            }}

        qty_in_tasks = sum(lines.mapped('quantity'))
        if qty_in_tasks > self.quantity:
            return {'warning': {
                'title': _("Se van a ajustar tareas"),
                'message': _(
                    "Hay %(qty)s unidades en tareas sin enviar. Al guardar se van "
                    "a quitar %(excess)s para que entren en la cantidad nueva."
                ) % {
                    'qty': qty_in_tasks,
                    'excess': qty_in_tasks - self.quantity,
                },
            }}

    def _make_room_in_tasks(self, new_qty):
        """
        Deja lugar en las tareas para la cantidad nueva.

        Misma lógica que Liberar: lo que ya salió a Digip o volvió no se toca y
        bloquea el cambio; lo que todavía no se envió se saca de la tarea.
        Corre ANTES de escribir la venta, porque si no la validación de
        update_wms_transfer_line cortaría sin darle lugar.
        """
        self.ensure_one()
        lines = self._get_task_lines_for_move()
        if not lines:
            return

        excess = sum(lines.mapped('quantity')) - new_qty
        if excess <= 0:
            return

        blocked = lines.filtered(lambda l: l.task_id.digip_state != 'no')
        qty_blocked = sum(blocked.mapped('quantity'))
        if qty_blocked > new_qty:
            raise UserError(_(
                "No se puede bajar [%(code)s] %(prod)s a %(qty)s: hay %(blocked)s "
                "unidades en tareas ya enviadas o recibidas (%(tasks)s).\n\n"
                "Anulá el envío de esas tareas antes de reducir."
            ) % {
                'code': self.product_id.default_code or '',
                'prod': self.product_id.display_name,
                'qty': new_qty,
                'blocked': qty_blocked,
                'tasks': ', '.join(sorted(set(blocked.mapped('task_id.name')))),
            })

        code = self.product_id.default_code or self.product_id.display_name
        #De la más nueva a la más vieja: se deshace lo último que se armó.
        pending = lines.filtered(
            lambda l: l.task_id.digip_state == 'no'
        ).sorted(key=lambda l: l.id, reverse=True)

        for line in pending:
            if excess <= 0:
                break

            task = line.task_id
            if line.quantity <= excess:
                qty = line.quantity
                excess -= qty
                line.unlink()
                task.message_post(body=_(
                    "Se eliminó la línea del producto [%(code)s] (%(qty)s u.) "
                    "porque se redujo el comprometido desde Stock ERP."
                ) % {'code': code, 'qty': qty})
            else:
                line.quantity -= excess
                task.message_post(body=_(
                    "Se redujo la línea del producto [%(code)s] en %(qty)s u. "
                    "porque se redujo el comprometido desde Stock ERP."
                ) % {'code': code, 'qty': excess})
                excess = 0

    def _recheck_compromised(self, old_taken):
        """
        Vuelve a evaluar si la línea entra en el disponible del producto.

        El disponible se mide devolviendo lo que esta misma línea tenía tomado
        antes del cambio: si no, se estaría descontando dos veces y una línea
        nunca podría crecer aunque hubiera stock.

        Si entra queda comprometida, si no entra queda sin comprometer y la
        línea de venta no disponible. No se corta el guardado: es el mismo
        criterio que usa ventas cuando se pide más de lo que hay.
        """
        self.ensure_one()
        stock_erp = self.stock_erp
        if not stock_erp:
            return

        disponible = stock_erp.disponible_unidades + old_taken
        fits = self.quantity_compromising <= disponible

        if self.is_compromised != fits:
            #El write sincroniza is_compromised hacia la línea de venta.
            self.is_compromised = fits
        if self.sale_line_id and self.sale_line_id.is_available != fits:
            self.sale_line_id.is_available = fits

        #El total se rearma desde las líneas, no por deltas.
        stock_erp.corregir_comprometido_total()

    def _apply_quantity_change(self, old_state):
        """
        Aplica la edición del comprometido inicial.

        Escribe sobre la venta para que bajen transferencia y tareas, con su
        validación incluida. El comprometido lo reevalúa acá y no en
        update_stock_erp, porque ese método toma la cantidad del movimiento
        como valor viejo y en este punto ya está cambiada.
        """
        for record in self:
            sale_line = record.sale_line_id
            if not sale_line or record.type != 'reserve':
                continue
            #Si coincide no hubo edición: puede ser el rebote de otro flujo.
            if sale_line.product_uom_qty == record.quantity:
                continue

            if record.quantity <= 0:
                raise UserError(_(
                    "El comprometido inicial de [%(code)s] %(prod)s debe ser "
                    "mayor a cero.\n\n"
                    "Para dejar la línea sin comprometer usá Liberar."
                ) % {
                    'code': record.product_id.default_code or '',
                    'prod': record.product_id.display_name,
                })

            sale_line.write({'product_uom_qty': record.quantity})
            record._recheck_compromised(old_state.get(record.id, 0))

    def write(self, vals):
        #El guard evita el ida y vuelta: al escribir la venta, update_stock_erp
        #vuelve a escribir quantity sobre el movimiento.
        propagate_qty = 'quantity' in vals and not self.env.context.get('skip_move_qty_sync')

        #Lo que cada línea tenía tomado del disponible antes del cambio.
        old_taken = {}
        if propagate_qty:
            old_taken = {
                record.id: record.quantity_compromising if record.is_compromised else 0
                for record in self
            }

        res = super().write(vals)

        #Único punto de sincronización: cubre a todos los que escriben el flag,
        #incluidos consume_stock y la cancelación de tareas, que antes movían
        #el movimiento y dejaban la línea de venta desfasada.
        if 'is_compromised' in vals:
            self.sync_sale_line_compromised()

        #El estado Entregado lo sincroniza el write del módulo base.
        if propagate_qty:
            self.with_context(skip_move_qty_sync=True)._apply_quantity_change(old_taken)

        return res

    def recompute_task_ids(self):
        """
        Rearma el vínculo con las tareas desde las líneas de tarea.
        Hace falta para el histórico, donde task_ids solo se llenaba al enviar
        a Digip y por eso quedó incompleto.
        """
        lines_by_move = self._get_task_lines_by_move()
        for record in self:
            #Sin línea de venta ni preselección no hay forma de identificar las
            #tareas: se deja como está en vez de borrar los vínculos que haya.
            if not record._has_task_anchor():
                continue

            tasks = lines_by_move.get(record.id, self.env['wms.task.line']).mapped('task_id')
            if set(tasks.ids) != set(record.task_ids.ids):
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
        Informa cuánto de este movimiento ya pasó por Digip, contra el total.

        Cuentan las dos mitades del ciclo:
          - en curso (sent/pending/preparation): se envió a preparar, por la
            cantidad pedida, porque todavía no se sabe cuánto va a salir
          - terminadas (received/remitido/completed): ya volvió, por lo
            efectivamente pickeado, que es lo que sumó a la cantidad entregada

        Se compara contra 'quantity' y no contra 'quantity_compromising', porque
        este último ya viene descontado por lo entregado: si se comparara contra
        él, una entrega parcial desaparecería de los dos lados y nunca se vería
        el estado parcial.

        Las canceladas y deshechas quedan afuera por state_preparation, y si se
        anula un envío la tarea vuelve a 'no' y deja de sumar.
        """
        lines_by_move = self._get_task_lines_by_move()
        for record in self:
            base = record.quantity or record.quantity_compromising or 0
            lines = lines_by_move.get(record.id, self.env['wms.task.line'])

            qty_sent = sum(
                line.quantity for line in lines
                if line.task_id.digip_state in DIGIP_IN_PROGRESS_STATES
            )
            #Si la tarea terminó sin pickeado registrado se toma la cantidad
            #pedida: get_digip_state marca 'remitido' directo, sin pasar por
            #get_digip, y ahí quantity_picked queda en cero. Cuando Digip
            #realmente no pickeó nada, la línea ya fue eliminada de la tarea.
            qty_delivered = sum(
                (line.quantity_picked or line.quantity) for line in lines
                if line.task_id.digip_state in DIGIP_DONE_STATES
            )
            qty_in_digip = qty_sent + qty_delivered

            if qty_in_digip <= 0:
                record.digip = 'no'
            elif base <= 0 or qty_in_digip >= base:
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
    