# -*- coding: utf-8 -*-

import psycopg2

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from .common import ItCase


@tagged('post_install', '-at_install')
class TestAssignment(ItCase):
    """La invariante central: el stock disponible no puede mentir."""

    def test_sequence_applies(self):
        """El bug original: los registros se llamaban «Nuevo» para siempre."""
        assignment = self._new_assignment(asset=self.asset_a)

        self.assertNotEqual(assignment.name, 'Nuevo')
        self.assertTrue(assignment.name.startswith('ASG/'))
        self.assertTrue(self.asset_a.name.startswith('EQ/'))

    def test_reference_is_monthly(self):
        """ASG/AAAA/MM/00001, con el contador reiniciando cada mes."""
        today = fields.Date.context_today(self.Assignment)
        expected_prefix = 'ASG/%s/' % today.strftime('%Y/%m')

        first = self._new_assignment(asset=self.asset_a)
        second = self._new_assignment(asset=self.asset_b)

        self.assertTrue(first.name.startswith(expected_prefix), first.name)
        self.assertTrue(second.name.startswith(expected_prefix), second.name)

        # El rango del mes en curso existe y es solo de ese mes.
        sequence = self.env.ref(
            'it_inside_enhancement.seq_it_inside_enhancement_it_assignment')
        date_range = self.env['ir.sequence.date_range'].search([
            ('sequence_id', '=', sequence.id),
            ('date_from', '<=', today),
            ('date_to', '>=', today),
        ])

        self.assertTrue(date_range)
        self.assertEqual(date_range.date_from, today.replace(day=1))
        self.assertLess(
            (date_range.date_to - date_range.date_from).days, 31)

    def test_cannot_cancel_a_delivered_assignment(self):
        """Cancelar liberaría el equipo sin registrar cómo volvió."""
        assignment = self._new_assignment(asset=self.asset_a)
        assignment.action_deliver()

        with self.assertRaises(UserError):
            assignment.action_cancel()

    def test_can_cancel_a_reserved_assignment(self):
        assignment = self._new_assignment(asset=self.asset_a)
        assignment.action_reserve()

        assignment.action_cancel()

        self.assertEqual(assignment.state, 'cancelled')
        self.assertTrue(self.asset_a.is_available)

    def test_catalog_overview_shape(self):
        data = self.Catalog.get_overview_data()

        self.assertIn('buckets', data)
        self.assertIn('shortages', data)

        by_type = {bucket['type']: bucket for bucket in data['buckets']}

        self.assertIn('product', by_type)
        self.assertTrue(by_type['product']['has_stock'])
        self.assertEqual(by_type['product']['available'], 2)

        self.assertIn('license', by_type)
        self.assertTrue(by_type['license']['has_seats'])
        self.assertEqual(by_type['license']['seats'], 2)

    def test_deliver_and_return_cycle(self):
        """Entregar saca la unidad de disponibles; devolver la repone."""
        assignment = self._new_assignment(asset=self.asset_a)
        self.assertTrue(self.asset_a.is_available)

        assignment.action_deliver()

        self.assertEqual(assignment.state, 'active')
        self.assertTrue(assignment.date_assign)
        self.assertFalse(self.asset_a.is_available)
        self.assertEqual(self.asset_a.current_assignment_id, assignment)
        self.assertEqual(self.asset_a.employee_id, self.employee)
        self.assertEqual(self.asset_a.availability_status, 'assigned')
        # El ciclo de vida no se toca: sigue siendo una unidad sana.
        self.assertEqual(self.asset_a.state, 'available')

        assignment._apply_return(condition='ok')

        self.assertEqual(assignment.state, 'returned')
        self.assertTrue(self.asset_a.is_available)
        self.assertFalse(self.asset_a.current_assignment_id)
        self.assertFalse(self.asset_a.employee_id)

    def test_return_with_fault_sends_to_maintenance(self):
        """De la condición de devolución sale el estado del equipo."""
        assignment = self._new_assignment(asset=self.asset_a)
        assignment.action_deliver()

        assignment._apply_return(condition='maintenance')

        self.assertEqual(self.asset_a.state, 'maintenance')
        self.assertFalse(self.asset_a.is_available)

    def test_double_booking_blocked_by_database(self):
        """Dos reservas vivas sobre la misma unidad no pueden coexistir.

        Lo garantiza el índice único parcial, no Python: dos técnicos en el
        mismo instante pasarían los dos por el constrains.
        """
        first = self._new_assignment(asset=self.asset_a)
        first.action_reserve()

        second = self._new_assignment(asset=self.asset_a)

        with self.assertRaises((psycopg2.IntegrityError, UserError, ValidationError)):
            with mute_logger('odoo.sql_db'):
                second.action_reserve()
                second.flush()

    def test_cannot_take_retired_unit(self):
        self.asset_a.action_set_retired()

        with self.assertRaises((UserError, ValidationError)):
            assignment = self._new_assignment(asset=self.asset_a)
            assignment.action_reserve()

    def test_cannot_retire_unit_in_someone_hands(self):
        assignment = self._new_assignment(asset=self.asset_a)
        assignment.action_deliver()

        with self.assertRaises(UserError):
            self.asset_a.action_set_retired()

    def test_maintenance_allowed_while_assigned(self):
        """Un equipo puede estar en mantenimiento y seguir asignado.

        Es justo lo que el modelo viejo no podía representar.
        """
        assignment = self._new_assignment(asset=self.asset_a)
        assignment.action_deliver()

        self.asset_a.action_set_maintenance()

        self.assertEqual(self.asset_a.state, 'maintenance')
        self.assertEqual(self.asset_a.current_assignment_id, assignment)

    def test_license_seats_are_enforced(self):
        """Una licencia de dos puestos no se entrega tres veces."""
        other_employee = self.env['hr.employee'].create({'name': 'Otro'})
        third_employee = self.env['hr.employee'].create({'name': 'Tercero'})

        first = self._new_assignment(catalog=self.license)
        first.action_deliver()

        second = self._new_assignment(
            catalog=self.license, employee_id=other_employee.id)
        second.action_deliver()

        self.assertEqual(self.license.seats_used, 2)
        self.assertEqual(self.license.seats_free, 0)

        with self.assertRaises(ValidationError):
            third = self._new_assignment(
                catalog=self.license, employee_id=third_employee.id)
            third.action_deliver()

    def test_product_requires_a_unit(self):
        with self.assertRaises(ValidationError):
            assignment = self._new_assignment()
            assignment.action_reserve()

    def test_protected_fields_locked_after_delivery(self):
        """Cambiar la unidad de una entrega ya hecha dejaría stock fantasma."""
        assignment = self._new_assignment(asset=self.asset_a)
        assignment.action_deliver()

        with self.assertRaises(UserError):
            assignment.asset_id = self.asset_b

    def test_cannot_delete_live_assignment(self):
        assignment = self._new_assignment(asset=self.asset_a)
        assignment.action_deliver()

        with self.assertRaises(UserError):
            assignment.unlink()

    def test_catalog_counters(self):
        self.assertEqual(self.notebook.asset_count, 2)
        self.assertEqual(self.notebook.available_count, 2)

        assignment = self._new_assignment(asset=self.asset_a)
        assignment.action_deliver()

        self.assertEqual(self.notebook.available_count, 1)
        self.assertEqual(self.notebook.assigned_count, 1)
