# -*- coding: utf-8 -*-
"""Asistente de aumento salarial (paritarias, acuerdos, ajustes).

Genera los ajustes de `hr.employee.salary` en BORRADOR para un grupo de
empleados, aplicando uno o varios tramos de aumento. Se dejan en borrador
a propósito: RRHH revisa los importes y recién ahí confirma.
"""

from odoo import models, fields, api
from odoo.exceptions import ValidationError


class HrSalaryIncreaseWizard(models.TransientModel):
    _name = 'hr.salary.increase.wizard'
    _description = 'Aumento salarial por paritaria'

    # ---------------- Selección de empleados ----------------
    employee_type = fields.Selection([
        ('employee', 'Fijos'),
        ('eventual', 'Eventuales'),
        ('all', 'Todos'),
    ], string='Tipo de Empleado', default='employee', required=True)

    work_site_id = fields.Many2one('hr.work.site', string='Establecimiento')
    work_area_id = fields.Many2one('hr.work.area', string='Área de trabajo')

    employee_ids = fields.Many2many(
        'hr.employee',
        string='Empleados',
        help='Empleados a los que se les genera el ajuste. Usá "Cargar '
             'empleados" para traerlos según los filtros de arriba.'
    )

    # ---------------- Datos del ajuste ----------------
    tipo_ajuste = fields.Selection([
        ('paritaria', 'Paritaria'),
        ('acuerdo', 'Acuerdo Empresa'),
        ('promocion', 'Promoción'),
        ('ajuste', 'Ajuste General'),
        ('otro', 'Otro'),
    ], string='Tipo de Ajuste', default='paritaria', required=True)

    notes = fields.Text(string='Notas', help='Se copia en cada ajuste generado.')

    line_ids = fields.One2many(
        'hr.salary.increase.wizard.line',
        'wizard_id',
        string='Tramos',
        help='Un tramo por fecha de aplicación. Los tramos se encadenan: el '
             'segundo se calcula sobre el resultado del primero.'
    )

    # ---------------- Resumen ----------------
    employee_count = fields.Integer(
        string='Empleados seleccionados', compute='_compute_employee_count')

    @api.depends('employee_ids')
    def _compute_employee_count(self):
        for wizard in self:
            wizard.employee_count = len(wizard.employee_ids)

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)

        # Un tramo vacío para que el formulario no arranque en blanco
        if 'line_ids' in fields_list and not res.get('line_ids'):
            res['line_ids'] = [(0, 0, {
                'name': 'Tramo 1',
                'date': fields.Date.context_today(self),
                'percentage': 0.0,
                'fixed_amount': 0.0,
            })]

        return res

    # ---------------- Acciones ----------------
    def action_load_employees(self):
        self.ensure_one()

        domain = [('state', '!=', 'inactive')]

        if self.employee_type != 'all':
            domain.append(('employee_type', '=', self.employee_type))

        if self.work_site_id:
            domain.append(('work_site_id', '=', self.work_site_id.id))

        if self.work_area_id:
            domain.append(('work_area_id', '=', self.work_area_id.id))

        self.employee_ids = self.env['hr.employee'].search(domain)

        return {
            'type': 'ir.actions.act_window',
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'new',
        }

    def _get_last_salary(self, employee):
        """Último ajuste vigente del empleado, base del aumento."""
        return self.env['hr.employee.salary'].search([
            ('employee_id', '=', employee.id),
            ('state', 'in', ['confirmed', 'expired']),
        ], order='date desc, id desc', limit=1)

    def action_apply(self):
        self.ensure_one()

        if not self.employee_ids:
            raise ValidationError('Seleccioná al menos un empleado.')

        if not self.line_ids:
            raise ValidationError('Cargá al menos un tramo de aumento.')

        for line in self.line_ids:
            if not line.date:
                raise ValidationError('Todos los tramos necesitan una fecha.')
            if not line.percentage and not line.fixed_amount:
                raise ValidationError(
                    'El tramo "%s" no tiene ni porcentaje ni monto fijo.'
                    % (line.name or line.date)
                )

        Salary = self.env['hr.employee.salary']
        tramos = self.line_ids.sorted(key=lambda l: l.date)

        created = Salary
        skipped = []

        for employee in self.employee_ids:
            last_salary = self._get_last_salary(employee)

            if not last_salary:
                # Sin un sueldo previo no hay base sobre la cual aplicar
                # el porcentaje: se informa en vez de inventar un número.
                skipped.append(employee.name)
                continue

            gross = last_salary.gross_salary
            real = last_salary.real_salary
            bank = last_salary.bank_salary

            for tramo in tramos:
                factor = 1.0 + (tramo.percentage or 0.0) / 100.0
                extra = tramo.fixed_amount or 0.0

                gross = gross * factor + extra
                real = real * factor + extra
                bank = bank * factor + extra

                created |= Salary.create({
                    'employee_id': employee.id,
                    'date': tramo.date,
                    'gross_salary': gross,
                    'real_salary': real,
                    'bank_salary': bank,
                    'tipo_ajuste': self.tipo_ajuste,
                    'state': 'draft',
                    'notes': self._build_notes(tramo),
                })

        if not created:
            raise ValidationError(
                'No se generó ningún ajuste. Los empleados seleccionados no '
                'tienen un sueldo confirmado previo sobre el cual aplicar el '
                'aumento.'
            )

        if skipped:
            created[0].message_post(body=(
                'Empleados omitidos por no tener sueldo previo confirmado: %s'
                % ', '.join(skipped)
            ))

        return {
            'type': 'ir.actions.act_window',
            'name': 'Ajustes generados (en borrador)',
            'res_model': 'hr.employee.salary',
            'view_mode': 'tree,form',
            'domain': [('id', 'in', created.ids)],
            'target': 'current',
        }

    def _build_notes(self, tramo):
        partes = []

        if tramo.percentage:
            partes.append('%.2f%%' % tramo.percentage)

        if tramo.fixed_amount:
            partes.append('suma fija %.2f' % tramo.fixed_amount)

        detalle = ' + '.join(partes)
        base = '%s (%s)' % (tramo.name or 'Tramo', detalle)

        if self.notes:
            return '%s\n%s' % (base, self.notes)

        return base


class HrSalaryIncreaseWizardLine(models.TransientModel):
    _name = 'hr.salary.increase.wizard.line'
    _description = 'Tramo de aumento salarial'
    _order = 'date, id'

    wizard_id = fields.Many2one(
        'hr.salary.increase.wizard', required=True, ondelete='cascade')
    name = fields.Char(string='Descripción', default='Tramo')
    date = fields.Date(string='Fecha de aplicación', required=True)
    percentage = fields.Float(string='Porcentaje (%)', digits=(12, 4))
    fixed_amount = fields.Float(string='Suma fija')
