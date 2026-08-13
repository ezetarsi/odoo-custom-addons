# -*- coding: utf-8 -*-

from odoo.tests.common import TransactionCase


class ItCase(TransactionCase):
    """Datos mínimos compartidos por los tests del módulo."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        cls.Ticket = cls.env['it.ticket']
        cls.Assignment = cls.env['it.assignment']
        cls.Asset = cls.env['it.asset']
        cls.Catalog = cls.env['it.catalog']

        cls.stage_new = cls.env.ref('it_inside_enhancement.stage_it_new')
        cls.stage_diagnosis = cls.env.ref('it_inside_enhancement.stage_it_diagnosis')
        cls.stage_progress = cls.env.ref('it_inside_enhancement.stage_it_progress')
        cls.stage_waiting = cls.env.ref('it_inside_enhancement.stage_it_waiting')
        cls.stage_done = cls.env.ref('it_inside_enhancement.stage_it_done')
        cls.team = cls.env.ref('it_inside_enhancement.team_it_support')

        cls.agent = cls.env['res.users'].create({
            'name': 'Técnico de prueba',
            'login': 'it_agent_test',
            'email': 'agente@ejemplo.test',
            'groups_id': [(4, cls.env.ref(
                'it_inside_enhancement.group_it_agent').id)],
        })

        cls.requester = cls.env['res.users'].create({
            'name': 'Solicitante de prueba',
            'login': 'it_requester_test',
            'email': 'solicitante@ejemplo.test',
            'groups_id': [(6, 0, [cls.env.ref('base.group_user').id])],
        })

        cls.employee = cls.env['hr.employee'].create({
            'name': 'Solicitante de prueba',
            'user_id': cls.requester.id,
        })

        # Producto con unidad física.
        cls.notebook = cls.Catalog.create({
            'name': 'Notebook de prueba',
            'code': 'NB-TEST',
            'type': 'product',
        })

        # Licencia con cupo: dos puestos y nada más.
        cls.license = cls.Catalog.create({
            'name': 'Licencia de prueba',
            'code': 'LIC-TEST',
            'type': 'license',
            'requires_asset': False,
            'seats': 2,
        })

        cls.asset_a = cls.Asset.create({
            'catalog_id': cls.notebook.id,
            'serial_number': 'SN-TEST-A',
        })
        cls.asset_b = cls.Asset.create({
            'catalog_id': cls.notebook.id,
            'serial_number': 'SN-TEST-B',
        })

    def _new_ticket(self, **values):
        base = {
            'subject': 'Ticket de prueba',
            'requester_user_id': self.requester.id,
            'requester_employee_id': self.employee.id,
            'team_id': self.team.id,
        }
        base.update(values)
        return self.Ticket.create(base)

    def _new_assignment(self, catalog=None, asset=None, **values):
        base = {
            'catalog_id': (catalog or self.notebook).id,
            'employee_id': self.employee.id,
        }
        if asset is not None:
            base['asset_id'] = asset.id
        base.update(values)
        return self.Assignment.create(base)
