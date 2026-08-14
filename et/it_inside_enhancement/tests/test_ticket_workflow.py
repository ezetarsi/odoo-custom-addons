# -*- coding: utf-8 -*-

from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import ItCase


@tagged('post_install', '-at_install')
class TestTicketWorkflow(ItCase):

    def test_sequence_and_defaults(self):
        ticket = self._new_ticket()

        self.assertTrue(ticket.name.startswith('HD/'))
        self.assertEqual(ticket.stage_id, self.stage_new)
        self.assertFalse(ticket.is_closed)

    def test_priority_comes_from_matrix(self):
        ticket = self._new_ticket(impact='high', urgency='high')
        self.assertEqual(ticket.priority, '3')

        ticket.write({'impact': 'medium', 'urgency': 'low'})
        self.assertEqual(ticket.priority, '0')

        # Sigue siendo editable a mano pese a ser calculada.
        ticket.priority = '2'
        self.assertEqual(ticket.priority, '2')

    def test_invalid_transition_is_blocked(self):
        """De «Nuevo» no se salta directo a «En curso»."""
        ticket = self._new_ticket(assigned_user_id=self.agent.id)

        with self.assertRaises(UserError):
            ticket.stage_id = self.stage_progress

    def test_in_progress_requires_assignee(self):
        ticket = self._new_ticket()

        with self.assertRaises(UserError):
            ticket.stage_id = self.stage_diagnosis

    def test_cannot_close_without_resolution_type(self):
        ticket = self._new_ticket(assigned_user_id=self.agent.id)
        ticket.stage_id = self.stage_diagnosis
        ticket.stage_id = self.stage_progress

        with self.assertRaises(UserError):
            ticket.action_resolve()

    def test_resolve_seals_closing_date(self):
        ticket = self._new_ticket(assigned_user_id=self.agent.id)
        ticket.stage_id = self.stage_diagnosis
        ticket.stage_id = self.stage_progress
        ticket.resolution_type = 'solved'
        ticket.resolution = 'Se cambió el cargador.'

        ticket.action_resolve()

        self.assertTrue(ticket.is_closed)
        self.assertTrue(ticket.date_closed)
        self.assertEqual(ticket.stage_id.stage_type, 'done')

    def test_reopening_clears_closing_date(self):
        """Arrastrar fuera de «Resuelto» tiene que limpiar la fecha de cierre."""
        ticket = self._new_ticket(assigned_user_id=self.agent.id)
        ticket.stage_id = self.stage_diagnosis
        ticket.stage_id = self.stage_progress
        ticket.resolution_type = 'solved'
        ticket.action_resolve()
        self.assertTrue(ticket.date_closed)

        ticket.action_reopen()

        self.assertFalse(ticket.is_closed)
        self.assertFalse(ticket.date_closed)

    def test_taking_ticket_records_first_response(self):
        ticket = self._new_ticket()
        self.assertFalse(ticket.date_first_response)

        ticket.with_user(self.agent).action_take()

        self.assertEqual(ticket.assigned_user_id, self.agent)
        self.assertTrue(ticket.date_first_response)

    def test_requester_reply_reopens_from_waiting(self):
        """El agujero clásico: el ticket se muere esperando al usuario."""
        ticket = self._new_ticket(assigned_user_id=self.agent.id)
        ticket.stage_id = self.stage_diagnosis
        ticket.stage_id = self.stage_waiting
        self.assertTrue(ticket.stage_id.stops_sla)

        ticket.with_user(self.requester).message_post(
            body='Sigue sin andar',
            message_type='comment',
            subtype_xmlid='mail.mt_comment',
        )

        ticket.invalidate_cache()
        self.assertEqual(ticket.stage_id.stage_type, 'in_progress')
        self.assertFalse(ticket.sla_pause_start)

    def test_agent_reply_does_not_reopen(self):
        ticket = self._new_ticket(assigned_user_id=self.agent.id)
        ticket.stage_id = self.stage_diagnosis
        ticket.stage_id = self.stage_waiting

        ticket.with_user(self.agent).message_post(
            body='Seguimos esperando respuesta',
            message_type='comment',
            subtype_xmlid='mail.mt_comment',
        )

        ticket.invalidate_cache()
        self.assertEqual(ticket.stage_id, self.stage_waiting)

    def test_generate_assignments_respects_quantity(self):
        """Una línea de 2 genera 2 reservas, no una."""
        ticket = self._new_ticket(type='request')
        self.env['it.ticket.line'].create({
            'ticket_id': ticket.id,
            'catalog_id': self.notebook.id,
            'quantity': 2,
        })

        ticket.action_generate_assignments()

        self.assertEqual(len(ticket.assignment_ids), 2)
        self.assertEqual(ticket.line_ids.state, 'done')
        self.assertEqual(
            set(ticket.assignment_ids.mapped('asset_id')),
            {self.asset_a, self.asset_b},
        )

    def test_generate_assignments_fails_when_short(self):
        """Si faltan unidades, falla entero y dice cuántas hay."""
        ticket = self._new_ticket(type='request')
        self.env['it.ticket.line'].create({
            'ticket_id': ticket.id,
            'catalog_id': self.notebook.id,
            'quantity': 5,
        })

        with self.assertRaises(UserError):
            ticket.action_generate_assignments()

        self.assertFalse(ticket.assignment_ids)

    def test_dashboard_data_shape(self):
        self._new_ticket(assigned_user_id=self.agent.id)

        data = self.Ticket.with_user(self.agent).get_dashboard_data()

        for key in ('breached', 'due_today', 'assigned', 'blocked',
                    'unassigned', 'resolved_week', 'avg_resolution'):
            self.assertIn(key, data)

        self.assertGreaterEqual(data['assigned'], 1)
