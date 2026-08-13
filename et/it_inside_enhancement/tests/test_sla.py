# -*- coding: utf-8 -*-

from datetime import timedelta

from odoo import fields
from odoo.tests import tagged

from .common import ItCase


@tagged('post_install', '-at_install')
class TestSla(ItCase):

    def test_policy_is_picked_by_priority(self):
        urgent = self._new_ticket(impact='high', urgency='high')
        low = self._new_ticket(impact='low', urgency='low')

        self.assertEqual(urgent.priority, '3')
        self.assertEqual(
            urgent.sla_id, self.env.ref('it_inside_enhancement.sla_it_urgent'))
        self.assertEqual(
            low.sla_id, self.env.ref('it_inside_enhancement.sla_it_low'))

    def test_more_specific_policy_wins(self):
        """Una política del equipo le gana a la genérica de misma prioridad."""
        specific = self.env['it.sla'].create({
            'name': 'Urgente del equipo',
            'priority': '3',
            'team_id': self.team.id,
            'time_to_close': 2,
            'use_calendar': False,
        })

        ticket = self._new_ticket(impact='high', urgency='high')

        self.assertEqual(ticket.sla_id, specific)

    def test_deadline_is_computed(self):
        ticket = self._new_ticket(impact='high', urgency='high')

        self.assertTrue(ticket.date_deadline)
        self.assertGreater(ticket.date_deadline, ticket.create_date)
        self.assertEqual(ticket.sla_status, 'on_track')

    def test_urgent_ignores_working_hours(self):
        """Si se cae el servidor un sábado, el plazo corre igual."""
        ticket = self._new_ticket(impact='high', urgency='high')

        expected = ticket.create_date + timedelta(
            hours=ticket.sla_id.time_to_close)

        self.assertFalse(ticket.sla_id.use_calendar)
        self.assertEqual(ticket.date_deadline, expected)

    def test_breached_when_deadline_passed(self):
        ticket = self._new_ticket(impact='high', urgency='high')

        # Envejecemos el ticket moviéndole la fecha de creación.
        ticket.write({'create_date': fields.Datetime.now() - timedelta(days=2)})
        ticket._compute_date_deadline()
        ticket._compute_sla_status()

        self.assertEqual(ticket.sla_status, 'breached')

    def test_waiting_stage_pauses_the_clock(self):
        ticket = self._new_ticket(
            impact='high', urgency='high', assigned_user_id=self.agent.id)
        ticket.stage_id = self.stage_diagnosis

        ticket.stage_id = self.stage_waiting

        self.assertEqual(ticket.sla_status, 'paused')
        self.assertTrue(ticket.sla_pause_start)

        # Simulamos una hora en espera y salimos.
        ticket.write({
            'sla_pause_start': fields.Datetime.now() - timedelta(hours=1),
        })
        deadline_before = ticket.date_deadline

        ticket.stage_id = self.stage_progress

        self.assertFalse(ticket.sla_pause_start)
        self.assertGreater(ticket.sla_paused_hours, 0.9)
        self.assertGreater(ticket.date_deadline, deadline_before)
        self.assertNotEqual(ticket.sla_status, 'paused')

    def test_first_response_sla(self):
        ticket = self._new_ticket(impact='high', urgency='high')

        self.assertTrue(ticket.date_assign_deadline)
        self.assertEqual(ticket.assign_sla_status, 'on_track')

        ticket.with_user(self.agent).action_take()

        self.assertEqual(ticket.assign_sla_status, 'met')
        self.assertGreaterEqual(ticket.time_to_first_response, 0)

    def test_first_response_breached(self):
        ticket = self._new_ticket(impact='high', urgency='high')

        ticket.write({'create_date': fields.Datetime.now() - timedelta(days=1)})
        ticket._compute_date_deadline()
        ticket._compute_sla_status()

        self.assertEqual(ticket.assign_sla_status, 'breached')

    def test_cron_refreshes_open_tickets(self):
        ticket = self._new_ticket(impact='high', urgency='high')
        ticket.write({'create_date': fields.Datetime.now() - timedelta(days=2)})
        ticket._compute_date_deadline()
        ticket.flush()

        self.Ticket._cron_refresh_sla()

        self.assertEqual(ticket.sla_status, 'breached')
