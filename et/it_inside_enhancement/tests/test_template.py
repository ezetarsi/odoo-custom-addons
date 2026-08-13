# -*- coding: utf-8 -*-

from odoo.tests import tagged

from .common import ItCase


@tagged('post_install', '-at_install')
class TestTicketTemplate(ItCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        cls.template = cls.env['it.ticket.template'].create({
            'name': 'Alta de empleado',
            'subject': 'Alta de {empleado}',
            'type': 'request',
            'team_id': cls.team.id,
            'impact': 'medium',
            'urgency': 'medium',
            'subtask_ids': [
                (0, 0, {'name': 'Crear usuario de {empleado}', 'sequence': 1}),
                (0, 0, {'name': 'Alta de correo', 'sequence': 2}),
                (0, 0, {'name': 'Configurar VPN', 'sequence': 3}),
            ],
            'line_ids': [
                (0, 0, {'catalog_id': cls.notebook.id, 'quantity': 1}),
            ],
        })

    def test_generates_parent_with_children(self):
        parent = self.template.generate_ticket(self.employee)

        self.assertEqual(len(parent.child_ids), 3)
        self.assertEqual(parent.template_id, self.template)
        self.assertEqual(parent.requester_employee_id, self.employee)
        self.assertEqual(parent.child_count, 3)

    def test_placeholder_is_replaced(self):
        parent = self.template.generate_ticket(self.employee)

        self.assertEqual(parent.subject, 'Alta de %s' % self.employee.name)
        self.assertIn(
            'Crear usuario de %s' % self.employee.name,
            parent.child_ids.mapped('subject'),
        )

    def test_lines_are_copied_and_reservable(self):
        parent = self.template.generate_ticket(self.employee)

        self.assertEqual(len(parent.line_ids), 1)
        self.assertEqual(parent.line_ids.catalog_id, self.notebook)

        parent.action_generate_assignments()

        self.assertEqual(len(parent.assignment_ids), 1)
        self.assertEqual(parent.assignment_ids.state, 'reserved')

    def test_subtasks_inherit_team(self):
        parent = self.template.generate_ticket(self.employee)

        for child in parent.child_ids:
            self.assertEqual(child.team_id, self.team)
            self.assertEqual(child.parent_id, parent)

    def test_wizard_generates_and_returns_action(self):
        wizard = self.env['it.ticket.template.apply'].create({
            'template_id': self.template.id,
            'employee_id': self.employee.id,
        })

        action = wizard.action_generate()

        self.assertEqual(action['res_model'], 'it.ticket')
        self.assertTrue(action['res_id'])
