from odoo import models, fields


class HelpdeskStage(models.Model):
    _name = 'helpdesk.stage'
    _description = 'Estado Ticket Helpdesk'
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