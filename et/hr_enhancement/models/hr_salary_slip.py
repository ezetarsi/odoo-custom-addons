# -*- coding: utf-8 -*-
"""Recibos de sueldo de empleados FIJOS.

Los eventuales se liquidan por hora en `hr.payroll.salary`; el fijo cobra un
sueldo y su recibo se arma por CONCEPTOS, en las tres columnas que exige el
art. 140 LCT: remunerativos, no remunerativos y descuentos.

Odoo no calcula la liquidación: la registra. Los aportes y contribuciones
cambian por decreto y por convenio, así que el cálculo queda donde
corresponde y acá se guarda el resultado, el detalle y el comprobante.
"""

from odoo import models, fields, api
from odoo.exceptions import ValidationError

MESES = [
    ('1', 'Enero'), ('2', 'Febrero'), ('3', 'Marzo'), ('4', 'Abril'),
    ('5', 'Mayo'), ('6', 'Junio'), ('7', 'Julio'), ('8', 'Agosto'),
    ('9', 'Septiembre'), ('10', 'Octubre'), ('11', 'Noviembre'),
    ('12', 'Diciembre'),
]


class HrSalaryConcept(models.Model):
    _name = 'hr.salary.concept'
    _description = 'Concepto de Liquidación'
    _order = 'concept_type, sequence, name'

    name = fields.Char(string='Concepto', required=True, translate=False)
    code = fields.Char(
        string='Código', required=True,
        help='Se usa para identificar el concepto al importar recibos.')
    concept_type = fields.Selection([
        ('remunerative', 'Remunerativo'),
        ('non_remunerative', 'No Remunerativo'),
        ('deduction', 'Descuento'),
    ], string='Tipo', required=True, default='remunerative')
    sequence = fields.Integer(string='Secuencia', default=10)
    active = fields.Boolean(string='Activo', default=True)
    note = fields.Text(string='Notas')

    # Odoo 19 ya no lee `_sql_constraints`. El atributo se llama
    # `_unique_code` para que la restricción en la base conserve el nombre
    # que tenía (`hr_salary_concept_unique_code`).
    _unique_code = models.Constraint(
        'UNIQUE(code)',
        'Ya existe un concepto con ese código.',
    )

    # Se busca por nombre o por código desde cualquier desplegable
    _rec_names_search = ['name', 'code']

    @api.depends('code', 'name')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = '[%s] %s' % (rec.code, rec.name)


class HrSalarySlip(models.Model):
    _name = 'hr.salary.slip'
    _description = 'Recibo de Sueldo'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'date_from desc, id desc'

    # Antes `display_name` estaba redefinido como almacenado y usado como
    # `_rec_name`. En 19 el nombre visible es siempre el calculado y su
    # búsqueda se arma sobre `_rec_name`, así que apuntarlo a sí mismo era
    # frágil. Queda solo el cálculo; la búsqueda va por el empleado.
    _rec_names_search = ['employee_id']

    employee_id = fields.Many2one(
        'hr.employee', string='Empleado', required=True, tracking=True,
        domain="[('employee_type', '=', 'employee')]",
        help='Solo empleados fijos: los eventuales se liquidan por hora en '
             'la Planilla de Eventuales.')

    # Datos que exige el art. 140 LCT en el recibo, copiados del legajo
    cuil = fields.Char(related='employee_id.cuil', string='CUIL', store=True)
    job_title = fields.Char(related='employee_id.job_title', string='Categoría')
    ingreso_date = fields.Date(
        related='employee_id.ingreso_date', string='Fecha de Ingreso')

    # Para analizar el costo por sede y por área
    work_site_id = fields.Many2one(
        related='employee_id.work_site_id', string='Establecimiento', store=True)
    work_area_id = fields.Many2one(
        related='employee_id.work_area_id', string='Área', store=True)

    date_from = fields.Date(string='Período Desde', required=True, tracking=True)
    date_to = fields.Date(string='Período Hasta', required=True, tracking=True)
    pay_month = fields.Selection(
        MESES, string='Mes', compute='_compute_period', store=True)
    pay_year = fields.Integer(
        string='Año', compute='_compute_period', store=True)

    run_id = fields.Many2one(
        'hr.salary.slip.run', string='Liquidación', ondelete='set null',
        index=True)

    state = fields.Selection([
        ('draft', 'Borrador'),
        ('confirmed', 'Confirmado'),
        ('paid', 'Pagado'),
        ('cancelled', 'Anulado'),
    ], string='Estado', default='draft', required=True, tracking=True)

    line_ids = fields.One2many(
        'hr.salary.slip.line', 'slip_id', string='Conceptos', copy=True)

    currency_id = fields.Many2one(
        'res.currency', string='Moneda', required=True,
        default=lambda self: self.env.company.currency_id.id)

    total_remunerative = fields.Monetary(
        string='Total Remunerativo', compute='_compute_totals', store=True)
    total_non_remunerative = fields.Monetary(
        string='Total No Remunerativo', compute='_compute_totals', store=True)
    total_deduction = fields.Monetary(
        string='Total Descuentos', compute='_compute_totals', store=True)
    net_amount = fields.Monetary(
        string='Neto a Cobrar', compute='_compute_totals', store=True,
        tracking=True)

    # Constancia de pago (art. 124 y 138 LCT)
    payment_date = fields.Date(string='Fecha de Pago', tracking=True)
    bank = fields.Char(related='employee_id.bank', string='Banco')
    cbu = fields.Char(related='employee_id.cbu', string='CBU')
    user_paid = fields.Many2one('res.users', string='Registrado por', readonly=True)

    document = fields.Binary(string='Recibo firmado (PDF)')
    document_name = fields.Char(string='Nombre del archivo')

    notes = fields.Text(string='Observaciones')

    # ------------------------------------------------------------------
    # Cálculos
    # ------------------------------------------------------------------
    @api.depends('employee_id', 'date_from', 'date_to')
    def _compute_display_name(self):
        for slip in self:
            if slip.employee_id and slip.date_from:
                slip.display_name = '%s - %s' % (
                    slip.date_from.strftime('%m/%Y'),
                    slip.employee_id.name,
                )
            else:
                slip.display_name = 'Recibo nuevo'

    @api.depends('date_to')
    def _compute_period(self):
        for slip in self:
            if slip.date_to:
                slip.pay_month = str(slip.date_to.month)
                slip.pay_year = slip.date_to.year
            else:
                slip.pay_month = False
                slip.pay_year = 0

    @api.depends('line_ids.amount', 'line_ids.concept_type')
    def _compute_totals(self):
        for slip in self:
            lines = slip.line_ids

            slip.total_remunerative = sum(
                lines.filtered(lambda l: l.concept_type == 'remunerative')
                .mapped('amount'))
            slip.total_non_remunerative = sum(
                lines.filtered(lambda l: l.concept_type == 'non_remunerative')
                .mapped('amount'))
            slip.total_deduction = sum(
                lines.filtered(lambda l: l.concept_type == 'deduction')
                .mapped('amount'))

            slip.net_amount = (
                slip.total_remunerative
                + slip.total_non_remunerative
                - slip.total_deduction
            )

    # ------------------------------------------------------------------
    # Validaciones
    # ------------------------------------------------------------------
    @api.constrains('date_from', 'date_to')
    def _check_period(self):
        for slip in self:
            if slip.date_from and slip.date_to and slip.date_from > slip.date_to:
                raise ValidationError(
                    'El "Desde" del período no puede ser posterior al "Hasta".')

    @api.constrains('employee_id', 'date_from', 'date_to', 'state')
    def _check_no_overlap(self):
        """Un empleado no puede tener dos recibos vigentes del mismo período."""
        for slip in self:
            if slip.state == 'cancelled':
                continue

            duplicated = self.search_count([
                ('id', '!=', slip.id),
                ('employee_id', '=', slip.employee_id.id),
                ('state', '!=', 'cancelled'),
                ('date_from', '<=', slip.date_to),
                ('date_to', '>=', slip.date_from),
            ])

            if duplicated:
                raise ValidationError(
                    '%s ya tiene un recibo que se superpone con este período. '
                    'Anulá el anterior antes de cargar uno nuevo.'
                    % slip.employee_id.name)

    @api.constrains('employee_id')
    def _check_employee_is_fijo(self):
        for slip in self:
            if slip.employee_id.employee_type == 'eventual':
                raise ValidationError(
                    'Los eventuales se liquidan por hora en la Planilla de '
                    'Eventuales, no con un recibo de sueldo.')

    # ------------------------------------------------------------------
    # Acciones
    # ------------------------------------------------------------------
    def action_confirm(self):
        for slip in self:
            if slip.state != 'draft':
                raise ValidationError(
                    'Solo se puede confirmar un recibo en Borrador.')

            if not slip.line_ids:
                raise ValidationError(
                    'El recibo de %s no tiene ningún concepto cargado.'
                    % slip.employee_id.name)

            slip.state = 'confirmed'

    def action_mark_paid(self):
        for slip in self:
            if slip.state != 'confirmed':
                raise ValidationError(
                    'Solo se puede marcar como Pagado un recibo Confirmado.')

            slip.write({
                'state': 'paid',
                'payment_date': slip.payment_date or fields.Date.context_today(slip),
                'user_paid': self.env.user.id,
            })

    def action_cancel(self):
        for slip in self:
            if slip.state == 'paid':
                raise ValidationError(
                    'No se puede anular un recibo ya pagado. Si hubo un error, '
                    'revertí el pago primero.')
            slip.state = 'cancelled'

    def action_draft(self):
        for slip in self:
            if slip.state not in ('confirmed', 'cancelled'):
                raise ValidationError(
                    'Solo se puede volver a Borrador un recibo Confirmado o '
                    'Anulado.')
            slip.state = 'draft'

    def action_unmark_paid(self):
        for slip in self:
            if slip.state != 'paid':
                raise ValidationError('El recibo no está marcado como pagado.')

            slip.write({
                'state': 'confirmed',
                'payment_date': False,
                'user_paid': False,
            })


class HrSalarySlipLine(models.Model):
    _name = 'hr.salary.slip.line'
    _description = 'Concepto del Recibo'
    _order = 'concept_type, sequence, id'

    slip_id = fields.Many2one(
        'hr.salary.slip', string='Recibo', required=True, ondelete='cascade')
    concept_id = fields.Many2one(
        'hr.salary.concept', string='Concepto', required=True,
        domain="[('active', '=', True)]")
    name = fields.Char(string='Detalle')
    concept_type = fields.Selection(
        related='concept_id.concept_type', string='Tipo', store=True)
    sequence = fields.Integer(related='concept_id.sequence', store=True)

    # Informativos: reproducen la columna del recibo (30 días, 5%, 10 hs)
    quantity = fields.Float(string='Cantidad', digits=(16, 2))
    rate = fields.Float(string='Unidad / %', digits=(16, 2))

    amount = fields.Monetary(string='Importe', required=True)
    currency_id = fields.Many2one(
        related='slip_id.currency_id', string='Moneda', store=True)

    @api.onchange('concept_id')
    def _onchange_concept_id(self):
        if self.concept_id and not self.name:
            self.name = self.concept_id.name

    @api.constrains('amount')
    def _check_amount_positive(self):
        for line in self:
            if line.amount < 0:
                raise ValidationError(
                    'Los importes se cargan en positivo. Para restar, usá un '
                    'concepto de tipo Descuento.')


class HrSalarySlipRun(models.Model):
    _name = 'hr.salary.slip.run'
    _description = 'Liquidación de Fijos'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'date_from desc, id desc'

    name = fields.Char(string='Nombre', required=True, tracking=True)
    date_from = fields.Date(string='Desde', required=True, tracking=True)
    date_to = fields.Date(string='Hasta', required=True, tracking=True)

    state = fields.Selection([
        ('draft', 'Borrador'),
        ('confirmed', 'Confirmada'),
        ('paid', 'Pagada'),
        ('cancelled', 'Anulada'),
    ], string='Estado', default='draft', required=True, tracking=True)

    slip_ids = fields.One2many('hr.salary.slip', 'run_id', string='Recibos')

    currency_id = fields.Many2one(
        'res.currency', string='Moneda', required=True,
        default=lambda self: self.env.company.currency_id.id)

    slip_count = fields.Integer(string='Recibos', compute='_compute_stats')
    paid_count = fields.Integer(string='Pagados', compute='_compute_stats')
    pending_count = fields.Integer(string='Pendientes', compute='_compute_stats')
    payment_progress = fields.Float(string='Avance', compute='_compute_stats')
    total_net = fields.Monetary(string='Total a Pagar', compute='_compute_stats')

    @api.depends('slip_ids.state', 'slip_ids.net_amount')
    def _compute_stats(self):
        for run in self:
            slips = run.slip_ids

            run.slip_count = len(slips)
            run.paid_count = len(slips.filtered(lambda s: s.state == 'paid'))
            run.pending_count = run.slip_count - run.paid_count
            run.payment_progress = (
                (run.paid_count / run.slip_count) * 100.0
                if run.slip_count else 0.0)
            run.total_net = sum(slips.mapped('net_amount'))

    @api.constrains('date_from', 'date_to')
    def _check_period(self):
        for run in self:
            if run.date_from and run.date_to and run.date_from > run.date_to:
                raise ValidationError(
                    'El "Desde" no puede ser posterior al "Hasta".')

    def action_generate_slips(self):
        """Crea un recibo en borrador por cada fijo activo que no lo tenga."""
        self.ensure_one()

        if self.state != 'draft':
            raise ValidationError(
                'Solo se pueden generar recibos en una liquidación en Borrador.')

        Slip = self.env['hr.salary.slip']

        employees = self.env['hr.employee'].search([
            ('employee_type', '=', 'employee'),
            ('state', '=', 'active'),
        ])

        # Se saltean los que ya tienen recibo vigente en el período, para
        # poder volver a apretar el botón sin duplicar nada.
        already = Slip.search([
            ('employee_id', 'in', employees.ids),
            ('state', '!=', 'cancelled'),
            ('date_from', '<=', self.date_to),
            ('date_to', '>=', self.date_from),
        ]).mapped('employee_id')

        created = Slip
        for employee in employees - already:
            created |= Slip.create({
                'employee_id': employee.id,
                'date_from': self.date_from,
                'date_to': self.date_to,
                'run_id': self.id,
                'currency_id': self.currency_id.id,
            })

        self.message_post(
            body='Se generaron %s recibos en borrador (%s empleados ya tenían '
                 'uno para este período).' % (len(created), len(already)))

        return True

    def action_confirm(self):
        for run in self:
            if run.state != 'draft':
                raise ValidationError(
                    'Solo se puede confirmar una liquidación en Borrador.')

            run.slip_ids.filtered(lambda s: s.state == 'draft').action_confirm()
            run.state = 'confirmed'

    def action_mark_all_paid(self):
        self.ensure_one()

        pending = self.slip_ids.filtered(lambda s: s.state == 'confirmed')

        if not pending:
            raise ValidationError('No hay recibos confirmados sin pagar.')

        pending.action_mark_paid()
        self.state = 'paid' if not self.slip_ids.filtered(
            lambda s: s.state == 'confirmed') else 'confirmed'

        self.message_post(body='Se marcaron %s recibos como pagados.' % len(pending))

    def action_cancel(self):
        for run in self:
            if run.slip_ids.filtered(lambda s: s.state == 'paid'):
                raise ValidationError(
                    'La liquidación tiene recibos ya pagados: anulalos uno por '
                    'uno si corresponde.')

            run.slip_ids.action_cancel()
            run.state = 'cancelled'
