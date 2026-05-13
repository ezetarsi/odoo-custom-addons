from odoo import models, fields


class ItStage(models.Model):
    _name = 'it.stage'
    _description = 'Estado Ticket IT'
    _order = 'sequence, id'

    name = fields.Char(
        string='Nombre',
        required=True
    )

    sequence = fields.Integer(
        string='Secuencia',
        default=10
    )

    fold = fields.Boolean(
        string='Plegado en Kanban'
    )

    is_closed = fields.Boolean(
        string='Estado cerrado'
    )