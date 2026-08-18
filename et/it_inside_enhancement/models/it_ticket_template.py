# -*- coding: utf-8 -*-

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .constants import IMPACT_LEVELS, TICKET_TYPE, URGENCY_LEVELS


class ItTicketTemplate(models.Model):
    """Trámites repetidos que siempre son las mismas seis cosas.

    Un alta de empleado no es un ticket: es un padre con subtareas y una
    lista de equipamiento. Sin plantilla, alguien las carga a mano cada vez
    y siempre se olvida de una.
    """

    _name = 'it.ticket.template'
    _description = 'Plantilla de Ticket IT'
    _order = 'sequence, name'

    name = fields.Char(
        string='Nombre',
        required=True,
        translate=True
    )

    sequence = fields.Integer(
        string='Secuencia',
        default=10
    )

    active = fields.Boolean(
        string='Activo',
        default=True
    )

    subject = fields.Char(
        string='Asunto del ticket',
        required=True,
        help='Podés usar {empleado} y se reemplaza por el nombre del '
             'empleado solicitante.'
    )

    description = fields.Text(
        string='Descripción'
    )

    type = fields.Selection(
        TICKET_TYPE,
        string='Tipo',
        required=True,
        default='request'
    )

    category_id = fields.Many2one(
        'it.category',
        string='Categoría'
    )

    team_id = fields.Many2one(
        'it.team',
        string='Grupo de soporte'
    )

    impact = fields.Selection(
        IMPACT_LEVELS,
        string='Impacto',
        default='low',
        required=True
    )

    urgency = fields.Selection(
        URGENCY_LEVELS,
        string='Urgencia',
        default='low',
        required=True
    )

    subtask_ids = fields.One2many(
        'it.ticket.template.subtask',
        'template_id',
        string='Subtareas'
    )

    line_ids = fields.One2many(
        'it.ticket.template.line',
        'template_id',
        string='Equipamiento a entregar'
    )

    ticket_ids = fields.One2many(
        'it.ticket',
        'template_id',
        string='Tickets generados'
    )

    ticket_count = fields.Integer(
        string='Generados',
        compute='_compute_ticket_count'
    )

    @api.depends('ticket_ids')
    def _compute_ticket_count(self):
        for template in self:
            template.ticket_count = len(template.ticket_ids)

    def _format_subject(self, template_text, employee):
        return (template_text or '').replace(
            '{empleado}', employee.name or ''
        ).strip()

    def action_open_wizard(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Generar «%s»') % self.name,
            'res_model': 'it.ticket.template.apply',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_template_id': self.id},
        }

    def generate_ticket(self, employee, user=False):
        """Crea el ticket padre con sus subtareas y sus líneas."""
        self.ensure_one()

        if not employee:
            raise UserError(_('Indicá el empleado para el que se genera.'))

        Ticket = self.env['it.ticket']
        requester_user = user or employee.user_id

        parent = Ticket.create({
            'subject': self._format_subject(self.subject, employee),
            'description': self.description,
            'type': self.type,
            'category_id': self.category_id.id,
            'team_id': self.team_id.id,
            'impact': self.impact,
            'urgency': self.urgency,
            'requester_employee_id': employee.id,
            'requester_user_id': requester_user.id if requester_user else False,
            'template_id': self.id,
            'line_ids': [
                (0, 0, {
                    'catalog_id': line.catalog_id.id,
                    'quantity': line.quantity,
                    'description': line.description,
                    'sequence': line.sequence,
                })
                for line in self.line_ids
            ],
        })

        for subtask in self.subtask_ids:
            Ticket.create({
                'subject': self._format_subject(subtask.name, employee),
                'description': subtask.description,
                'type': subtask.type,
                'category_id': (subtask.category_id or self.category_id).id,
                'team_id': (subtask.team_id or self.team_id).id,
                'impact': self.impact,
                'urgency': self.urgency,
                'requester_employee_id': employee.id,
                'requester_user_id': requester_user.id if requester_user else False,
                'parent_id': parent.id,
                'template_id': self.id,
            })

        return parent

    def action_open_tickets(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Tickets de «%s»') % self.name,
            'res_model': 'it.ticket',
            'view_mode': 'tree,kanban,form',
            'domain': [('template_id', '=', self.id)],
        }


class ItTicketTemplateSubtask(models.Model):
    _name = 'it.ticket.template.subtask'
    _description = 'Subtarea de Plantilla de Ticket IT'
    _order = 'template_id, sequence, id'

    template_id = fields.Many2one(
        'it.ticket.template',
        string='Plantilla',
        required=True,
        ondelete='cascade',
        index=True
    )

    sequence = fields.Integer(
        string='Secuencia',
        default=10
    )

    name = fields.Char(
        string='Asunto',
        required=True,
        help='Acepta {empleado} como reemplazo.'
    )

    description = fields.Text(
        string='Detalle'
    )

    type = fields.Selection(
        TICKET_TYPE,
        string='Tipo',
        required=True,
        default='request'
    )

    category_id = fields.Many2one(
        'it.category',
        string='Categoría',
        help='Si se deja vacío hereda la de la plantilla.'
    )

    team_id = fields.Many2one(
        'it.team',
        string='Grupo de soporte',
        help='Si se deja vacío hereda el de la plantilla.'
    )


class ItTicketTemplateLine(models.Model):
    _name = 'it.ticket.template.line'
    _description = 'Equipamiento de Plantilla de Ticket IT'
    _order = 'template_id, sequence, id'

    template_id = fields.Many2one(
        'it.ticket.template',
        string='Plantilla',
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
        required=True
    )

    quantity = fields.Integer(
        string='Cantidad',
        default=1,
        required=True
    )

    description = fields.Char(
        string='Detalle'
    )

    @api.constrains('quantity')
    def _check_quantity(self):
        for line in self:
            if line.quantity < 1:
                raise ValidationError(
                    _('La cantidad de una línea debe ser al menos 1.')
                )


class ItTicketTemplateApply(models.TransientModel):
    _name = 'it.ticket.template.apply'
    _description = 'Generar ticket desde una plantilla'

    template_id = fields.Many2one(
        'it.ticket.template',
        string='Plantilla',
        required=True
    )

    employee_id = fields.Many2one(
        'hr.employee',
        string='Empleado',
        required=True
    )

    subtask_count = fields.Integer(
        related='template_id.ticket_count',
        string='Tickets ya generados'
    )

    def action_generate(self):
        self.ensure_one()

        ticket = self.template_id.generate_ticket(self.employee_id)

        return {
            'type': 'ir.actions.act_window',
            'name': _('Ticket generado'),
            'res_model': 'it.ticket',
            'res_id': ticket.id,
            'view_mode': 'form',
        }
