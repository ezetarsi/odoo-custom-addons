from odoo import models, fields


class HrWorkSite(models.Model):
    _name = 'hr.work.site'
    _description = 'Sede / Establecimiento'
    _order = 'sequence, name'

    name = fields.Char(string='Nombre', required=True)
    code = fields.Char(string='Código')
    sequence = fields.Integer(string='Secuencia', default=10)
    active = fields.Boolean(string='Activo', default=True)

    address = fields.Char(string='Dirección')
    notes = fields.Text(string='Notas')

    notification_group_id = fields.Many2one(
        'res.groups',
        string='Grupo de notificación de licencias',
        ondelete='set null',
        help='Usuarios que reciben el aviso cuando se solicita una licencia '
             'para un empleado de este establecimiento. Si la solicitud llega '
             'sin empleado vinculado se notifica a todos los establecimientos.'
    )

    area_ids = fields.Many2many(
        'hr.work.area',
        'hr_work_area_site_rel',
        'site_id',
        'area_id',
        string='Áreas de trabajo'
    )

    employee_ids = fields.Many2many(
        'hr.employee',
        'hr_employee_work_site_rel',
        'site_id',
        'employee_id',
        string='Personal'
    )

    employee_count = fields.Integer(
        string='Personal',
        compute='_compute_employee_count'
    )

    def _compute_employee_count(self):
        for rec in self:
            # Registro nuevo sin guardar: su id es un NewId, que no se puede
            # mandar a la base (en 19 el formulario calcula estos campos
            # al abrir «Nuevo»). Todavía no tiene personal.
            if not rec._origin.id:
                rec.employee_count = 0
                continue
            rec.employee_count = self.env['hr.employee'].search_count([
                ('work_site_ids', 'in', [rec._origin.id]),
                ('state', '!=', 'inactive'),
            ])


class HrWorkArea(models.Model):
    _name = 'hr.work.area'
    _description = 'Área de Trabajo'
    _order = 'sequence, name'

    name = fields.Char(string='Nombre', required=True)
    sequence = fields.Integer(string='Secuencia', default=10)
    active = fields.Boolean(string='Activo', default=True)
    employee_id = fields.Many2one(
        'hr.employee', string='Jefe de Área',
        domain="[('state', '!=', 'inactive')]")

    # El alta y la baja de personal no las pide cualquiera: van marcadas por
    # área y no persona por persona, porque quien las pide es un puesto —el
    # de RRHH—, no alguien en particular. Se evalúa contra el área que tiene
    # cargada el empleado en su ficha, no contra la que elige en el
    # formulario: si no, alcanzaría con elegir «RRHH» para habilitarlas.
    portal_can_manage_staff = fields.Boolean(
        string='Puede pedir altas y bajas de personal',
        help='Quien trabaja en esta área ve en el portal de IT las opciones '
             'de alta y baja de empleados. Marcala solo en RRHH.'
    )
    employee_ids = fields.Many2many(
        'hr.employee',
        'hr_employee_work_area_rel',
        'area_id',
        'employee_id',
        string='Personal'
    )
    employee_count = fields.Integer(
        string='Personal',
        compute='_compute_employee_count'
    )

    def _compute_employee_count(self):
        for rec in self:
            # Registro nuevo sin guardar: su id es un NewId, que no se puede
            # mandar a la base (en 19 el formulario calcula estos campos
            # al abrir «Nuevo»). Todavía no tiene personal.
            if not rec._origin.id:
                rec.employee_count = 0
                continue
            rec.employee_count = self.env['hr.employee'].search_count([
                ('work_area_id', '=', rec._origin.id),
                ('state', '!=', 'inactive'),
            ])