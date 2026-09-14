# -*- coding: utf-8 -*-

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..models.constants import ASSIGNMENT_HOLDERS


class ItAssignmentBatch(models.TransientModel):
    """Entregar varias cosas de una vez sin dejar de registrarlas de a una.

    El kit de ingreso son seis cosas y cada una tiene su propia vida: una se
    devuelve al mes, otra se rompe, otra se da de baja. Por eso cada una
    sigue siendo su asignación. Lo que se junta acá es el trabajo de
    cargarlas: se elige a quién, se marca qué, y salen las seis juntas.
    """

    _name = 'it.assignment.batch'
    _description = 'Entrega de varios productos a la vez'

    assigned_to = fields.Selection(
        ASSIGNMENT_HOLDERS,
        string='Se entrega a',
        required=True,
        default='employee'
    )

    employee_id = fields.Many2one(
        'hr.employee',
        string='Empleado'
    )

    area_id = fields.Many2one(
        'it.area',
        string='Área de trabajo'
    )

    user_id = fields.Many2one(
        'res.users',
        string='Usuario',
        help='Sale del empleado. Sirve para vincular lo entregado con la '
             'cuenta con la que esa persona entra al sistema.'
    )

    kit_id = fields.Many2one(
        'it.kit',
        string='Kit',
        help='Carga de un saque todo lo que incluye. Después se puede sacar '
             'o agregar lo que haga falta antes de confirmar.'
    )

    date_assign = fields.Datetime(
        string='Fecha de entrega',
        default=fields.Datetime.now,
        required=True,
        help='Cargá la fecha real si estás registrando una entrega que ya pasó.'
    )

    mode = fields.Selection([
        ('deliver', 'Entregado: ya se lo llevó'),
        ('reserve', 'Reservado: apartado pero sin entregar'),
        ('draft', 'Borrador: para revisarlo antes'),
    ], string='¿En qué estado quedan?', default='deliver', required=True)

    ticket_id = fields.Many2one(
        'it.ticket',
        string='Ticket origen',
        help='Si la entrega sale de un pedido, queda enganchada al ticket.'
    )

    notes = fields.Text(
        string='Observaciones',
        help='Se copia en cada una de las asignaciones que se creen.'
    )

    line_ids = fields.One2many(
        'it.assignment.batch.line',
        'batch_id',
        string='Qué se entrega'
    )

    @api.onchange('assigned_to')
    def _onchange_assigned_to(self):
        if self.assigned_to == 'area':
            self.employee_id = False
            self.user_id = False
        else:
            self.area_id = False

    @api.onchange('employee_id')
    def _onchange_employee_id(self):
        if self.employee_id and self.employee_id.user_id:
            self.user_id = self.employee_id.user_id

    @api.onchange('kit_id')
    def _onchange_kit_id(self):
        """Carga el contenido del kit sin pisar lo que ya se haya agregado."""
        if not self.kit_id:
            return

        ya_cargados = self.line_ids.mapped('catalog_id')

        nuevas = [
            (0, 0, {
                'catalog_id': line.catalog_id.id,
                'quantity': line.quantity,
                'note': line.note,
            })
            for line in self.kit_id.line_ids
            if line.catalog_id not in ya_cargados
        ]

        if nuevas:
            self.line_ids = nuevas

        # Las líneas que acaba de traer el kit todavía no pasaron por la
        # expansión de accesorios: modificar line_ids acá adentro no vuelve a
        # disparar el onchange de line_ids.
        self._add_missing_accessories()

    @api.onchange('line_ids')
    def _onchange_line_ids(self):
        self._add_missing_accessories()

    def _add_missing_accessories(self):
        """El cargador sale con la notebook sin que nadie se acuerde.

        Se agrega como línea aparte y no como parte de la notebook: cada cosa
        tiene su propia asignación, y es lo que después permite que devuelva
        la notebook y se quede con el cargador, o al revés.

        Cada línea se expande una sola vez —de ahí `accessories_added`—: si
        el técnico borra el cargador porque esta persona ya tiene uno, no
        quiere que se lo vuelvan a agregar al tocar la línea siguiente.
        """
        cargados = self.line_ids.mapped('catalog_id')
        nuevas = []

        for line in self.line_ids:
            if line.accessories_added or not line.catalog_id:
                continue

            line.accessories_added = True

            for accesorio in line.catalog_id.accessory_ids:
                # Lo de uso interno no se le entrega a nadie: la asignación
                # fallaría recién al confirmar.
                if accesorio in cargados or accesorio.usage != 'user':
                    continue

                cargados |= accesorio
                nuevas.append((0, 0, {
                    'catalog_id': accesorio.id,
                    'quantity': 1,
                    'note': _('Va con %s') % line.catalog_id.name,
                    'accessories_added': True,
                }))

        if nuevas:
            self.line_ids = nuevas

    def _check_holder(self):
        self.ensure_one()

        if self.assigned_to == 'employee' and not self.employee_id:
            raise UserError(_('Elegí a qué empleado se le entrega.'))

        if self.assigned_to == 'area' and not self.area_id:
            raise UserError(_('Elegí a qué área de trabajo se le entrega.'))

    def _assignment_vals(self):
        """Una lista de valores por unidad a entregar.

        Las cantidades se expanden acá: tres cables son tres asignaciones,
        porque cada una se devuelve por separado y el stock se descuenta de
        a uno.
        """
        self.ensure_one()

        if not self.line_ids:
            raise UserError(_(
                'Agregá al menos una cosa para entregar, o elegí un kit.'
            ))

        comun = {
            'assigned_to': self.assigned_to,
            'employee_id': self.employee_id.id,
            'area_id': self.area_id.id,
            'user_id': self.user_id.id,
            'ticket_id': self.ticket_id.id,
            'date_assign': self.date_assign,
            'notes': self.notes,
        }

        vals_list = []
        usados = self.env['it.asset']

        for line in self.line_ids:
            catalog = line.catalog_id

            if catalog.requires_asset:
                if not line.asset_id:
                    raise UserError(_(
                        '«%s» se entrega como equipo físico: elegí cuál en la '
                        'línea.'
                    ) % catalog.display_name)

                if line.asset_id in usados:
                    raise UserError(_(
                        'El equipo %s está en dos líneas de la misma entrega.'
                    ) % line.asset_id.display_name)

                usados |= line.asset_id

                # Un equipo es uno: la cantidad no aplica y se ignora en
                # lugar de crear dos asignaciones de la misma unidad, que
                # el índice único rechazaría.
                vals_list.append(dict(
                    comun,
                    catalog_id=catalog.id,
                    asset_id=line.asset_id.id,
                ))
                continue

            if line.quantity < 1:
                raise UserError(_(
                    'La cantidad de «%s» tiene que ser al menos 1.'
                ) % catalog.display_name)

            for _unidad in range(line.quantity):
                vals_list.append(dict(comun, catalog_id=catalog.id))

        return vals_list

    def action_create(self):
        self.ensure_one()
        self._check_holder()

        assignments = self.env['it.assignment'].create(self._assignment_vals())

        # Las transiciones ya trabajan sobre varios registros a la vez, y
        # cada una hace lo suyo: descontar stock, fechar, validar la unidad.
        if self.mode == 'deliver':
            assignments.action_deliver()
        elif self.mode == 'reserve':
            assignments.action_reserve()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Entregado a %s') % (
                self.employee_id.name or self.area_id.display_name or ''
            ),
            'res_model': 'it.assignment',
            'view_mode': 'list,form',
            'domain': [('id', 'in', assignments.ids)],
        }


class ItAssignmentBatchLine(models.TransientModel):
    _name = 'it.assignment.batch.line'
    _description = 'Línea de una entrega múltiple'
    _order = 'sequence, id'

    batch_id = fields.Many2one(
        'it.assignment.batch',
        string='Entrega',
        required=True,
        ondelete='cascade'
    )

    sequence = fields.Integer(
        string='Secuencia',
        default=10
    )

    catalog_id = fields.Many2one(
        'it.catalog',
        string='Producto / Servicio',
        required=True,
        domain=[('usage', '=', 'user')]
    )

    requires_asset = fields.Boolean(
        related='catalog_id.requires_asset',
        string='Lleva ficha por unidad'
    )

    asset_id = fields.Many2one(
        'it.asset',
        string='Equipo',
        help='Cuál de las unidades se entrega. Solo aparecen las libres.'
    )

    quantity = fields.Integer(
        string='Cantidad',
        default=1,
        required=True
    )

    note = fields.Char(
        string='Aclaración'
    )

    # Marca que a esta línea ya se le agregaron sus accesorios. Sin esto, el
    # cargador que el técnico sacó a mano volvería a aparecer solo.
    accessories_added = fields.Boolean(
        string='Accesorios ya agregados'
    )

    @api.onchange('catalog_id')
    def _onchange_catalog_id(self):
        """Al cambiar de producto, la unidad elegida ya no aplica.

        El filtro de unidades libres va en el dominio de la vista, que se
        evalúa por línea: acá solo se limpia lo que quedó viejo.
        """
        self.asset_id = False

        # Producto nuevo, accesorios nuevos: los del anterior ya no aplican.
        self.accessories_added = False

        if self.catalog_id.requires_asset:
            self.quantity = 1
