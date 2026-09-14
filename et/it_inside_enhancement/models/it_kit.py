# -*- coding: utf-8 -*-

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class ItKit(models.Model):
    """Lo que se entrega junto: el kit de ingreso, el puesto de depósito.

    No es un producto ni se entrega como una unidad: es una lista de lo que
    hay que dar. Cada cosa sigue teniendo su propia asignación, porque cada
    una se devuelve, se rompe y se da de baja por separado. El kit existe
    para no tener que acordarse de las seis cosas ni cargarlas de a una.
    """

    _name = 'it.kit'
    _description = 'Kit de entrega'
    _order = 'sequence, name'

    name = fields.Char(
        string='Nombre',
        required=True,
        help='Ej: Kit de ingreso, Puesto de depósito, Kit de vendedor.'
    )

    sequence = fields.Integer(
        string='Secuencia',
        default=10
    )

    active = fields.Boolean(
        string='Activo',
        default=True
    )

    note = fields.Text(
        string='Notas',
        help='Para qué puesto es, qué conviene revisar antes de entregarlo.'
    )

    line_ids = fields.One2many(
        'it.kit.line',
        'kit_id',
        string='Contenido',
        copy=True
    )

    item_count = fields.Integer(
        string='Cosas que incluye',
        compute='_compute_item_count',
        store=True,
        help='Suma de las cantidades, no de las líneas: dos cables son dos.'
    )

    # v19: reemplaza a _sql_constraints; conserva el nombre it_kit_name_unique.
    _name_unique = models.Constraint(
        'unique(name)',
        'Ya existe un kit con ese nombre.',
    )

    @api.depends('line_ids.quantity')
    def _compute_item_count(self):
        for kit in self:
            kit.item_count = sum(kit.line_ids.mapped('quantity'))

    def action_deliver_kit(self):
        """Abre el asistente de entrega con este kit ya cargado."""
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Entregar %s') % self.name,
            'res_model': 'it.assignment.batch',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_kit_id': self.id},
        }


class ItKitLine(models.Model):
    _name = 'it.kit.line'
    _description = 'Contenido de un kit de entrega'
    _order = 'sequence, id'

    kit_id = fields.Many2one(
        'it.kit',
        string='Kit',
        required=True,
        ondelete='cascade',
        index=True
    )

    sequence = fields.Integer(
        string='Secuencia',
        default=10
    )

    catalog_id = fields.Many2one(
        'it.catalog',
        string='Producto / Servicio',
        required=True,
        # Lo de uso interno no se le entrega a nadie: si entrara al kit, la
        # entrega fallaría recién al confirmarla.
        domain=[('usage', '=', 'user')]
    )

    requires_asset = fields.Boolean(
        related='catalog_id.requires_asset',
        string='Lleva ficha por unidad'
    )

    quantity = fields.Integer(
        string='Cantidad',
        default=1,
        required=True,
        help='Cuántas unidades se entregan de esto. Cada unidad va a ser su '
             'propia asignación: es lo que después permite devolver una y '
             'dejar la otra.'
    )

    note = fields.Char(
        string='Aclaración',
        help='Ej: «con mouse inalámbrico», «el chico, no el de 27»'
    )

    @api.constrains('quantity')
    def _check_quantity(self):
        for line in self:
            if line.quantity < 1:
                raise ValidationError(_(
                    'La cantidad de «%s» tiene que ser al menos 1.'
                ) % line.catalog_id.display_name)
