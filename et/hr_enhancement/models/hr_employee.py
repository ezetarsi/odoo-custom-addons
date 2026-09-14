import logging

from odoo import models, fields, api
from datetime import datetime
from odoo.exceptions import ValidationError, UserError

_logger = logging.getLogger(__name__)

class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    # Marca de que la migración de `id_lector` a los campos por sede ya se
    # hizo. Borrar este parámetro es lo que la vuelve a habilitar.
    ID_LECTOR_MIGRATION_PARAM = 'hr_enhancement.id_lector_migration_done'

    # Horario laboral que asigna la acción de Lavalle. Es un ID de base y no
    # un XML ID: si en producción ese horario tiene otro número, hay que
    # cambiarlo acá.
    LAVALLE_SCHEDULE_ID = 6

    ingreso_date = fields.Date(string='Fecha de Ingreso', tracking=True)
    salida_date = fields.Date(string='Fecha de Salida', tracking=True)
    position = fields.Char(string='Puesto', tracking=True)
    # Sin `required` a nivel campo: la baja lo vacía para liberarlo. Es
    # único, y mientras siga ocupado por una ficha vieja el reingreso de esa
    # persona no se puede volver a cargar. La obligatoriedad mientras el
    # empleado está en curso la impone `_check_dni_required`.
    dni = fields.Char(string='DNI', tracking=True)
    dni_photo_front = fields.Binary('Foto DNI frontal', tracking=True)
    dni_photo_back = fields.Binary('Foto DNI Reverso', tracking=True)
    cuil = fields.Char(string='CUIL', tracking=True)
    celular = fields.Char(string='Celular', tracking=True)
    email_personal = fields.Char(string='Email', 
                         help='Email personal del empleado, no se usa para notificaciones.', tracking=True)
    #datos familiares
    spouse_dni = fields.Char(string='DNI del Cónyuge', tracking=True)
    is_children = fields.Boolean(string='Tiene Hijos', default=False, tracking=True)
    #relación de uno a muchos para los hijos
    children_ids = fields.One2many('hr.employee.children', 'employee_id', string='Hijos', tracking=True)
    #familiar a cargo
    dependent_name = fields.Char(string='Nombre del Familiar a Cargo', tracking=True)
    dependent_dni = fields.Char(string='DNI del Familiar a Cargo', tracking=True)
    #datos de cuenta bancaria
    bank = fields.Char(string='Banco', tracking=True)
    nro_account = fields.Char(string='Número de Cuenta', tracking=True)
    cbu = fields.Char(string='CBU', tracking=True)
    alias = fields.Char(string='Alias', tracking=True)

    # ------------------------------------------------------------------
    # Información salarial.
    #
    # El `groups=` va en la definición del campo, no solo en la vista: así
    # el bloqueo lo aplica el ORM y el sueldo tampoco se puede leer por
    # RPC, exportar a Excel ni ver desde un filtro. Con restringirlo solo
    # en la vista, cualquiera con acceso a empleados podía exportarlo.
    # ------------------------------------------------------------------
    salary_ids = fields.One2many(
        'hr.employee.salary', 'employee_id', string='Sueldos',
        groups='hr_enhancement.group_hr_salary')
    # Odoo 19: se llamaba `wage` y tapaba el `wage` nativo de hr.version, que
    # es el que usan las vistas de contrato y los informes del núcleo. Se
    # renombró a `current_wage`; la columna la renombra la pre-migración.
    current_wage = fields.Float(
        string="Sueldo Actual", compute="_compute_current_wage", store=True, tracking=True,
        groups='hr_enhancement.group_hr_salary')
    total_percentage_increase = fields.Float(
        string="Porcentaje Total de Incremento",
        compute='_compute_total_percentage_increase',
        store=True, tracking=True,
        groups='hr_enhancement.group_hr_salary'
    )
    # `alta_afip` se quitó: era el mismo dato que `ingreso_date` cargado en
    # dos campos, uno al lado del otro en el formulario, y con dos personas
    # completándolos terminaban discrepando sin que nadie supiera cuál valía.
    #
    # La columna sigue en la base -Odoo no la borra al sacar el campo del
    # modelo- así que lo cargado ahí no se perdió y se puede consultar por
    # SQL si hiciera falta. Lo que había y acá faltaba ya se copió: lo hace
    # `_migrate_alta_afip_to_ingreso`.
    #
    # El `alta_afip` de hr.license es otra cosa -el alta médica de una
    # licencia- y no se toca.
    #firma del empleado digital
    digital_signature = fields.Binary('Firma Digital (PNG)', tracking=True)
    digital_signature_name = fields.Char('Nombre de la Firma Digital')
    #licencias asignadas
    license_ids = fields.One2many('hr.license', 'employee_id', string='Licencias Asignadas')
    #contador de licencias asignadas
    license_count = fields.Integer(string='Cantidad de Licencias Asignadas', compute='_compute_license_count', store=True)

    # Permisos y ausencias parciales. Sin `store`: el contador se usa solo
    # en el botón de la ficha y no vale la pena una columna más.
    absence_ids = fields.One2many(
        'hr.absence', 'employee_id', string='Permisos')
    absence_count = fields.Integer(
        string='Cantidad de Permisos', compute='_compute_absence_count')
    # ------------------------------------------------------------------
    # Domicilio.
    #
    # Reemplaza a `location_id`, que apuntaba a hr.location y no llegó a
    # usarse en ninguna vista.
    # ------------------------------------------------------------------
    direction = fields.Char(string='Dirección', tracking=True)

    # Many2one y no Char: `res.country.state` es un modelo, y el dominio
    # por país solo tiene sentido sobre una relación. Como Char, además,
    # el primer argumento posicional se toma como `string` y chocaba con
    # el `string='Localidad'` de más adelante: el módulo no cargaba.
    #
    # El dominio va por CÓDIGO de país y no por el id 10: los ids de
    # `res.country` no son estables entre bases.
    locality = fields.Many2one(
        'res.country.state',
        string='Localidad',
        domain="[('country_id.code', '=', 'AR')]",
        ondelete='set null',
        tracking=True,
        help='En Argentina `res.country.state` son las provincias. Si '
             'además necesitás la localidad o ciudad, hace falta un campo '
             'de texto aparte.')
    zip_code = fields.Char(string='Código Postal', tracking=True)

    # ------------------------------------------------------------------
    # Cobertura de salud y convenio.
    # ------------------------------------------------------------------
    agreement = fields.Boolean(
        string='Bajo convenio', tracking=True,
        help='Marcado, la relación laboral se rige por convenio colectivo.')
    prepaid_plan_id = fields.Many2one(
        'hr.prepaid.plan',
        string='Prepaga',
        ondelete='set null',
        tracking=True,
        help='Se elige del catálogo para que la misma entidad no quede '
             'cargada de cinco formas distintas y se pueda agrupar y '
             'exportar.')


    # ------------------------------------------------------------------
    # Datos de la baja.
    #
    # Viven en `hr.employee.offboard`, pero se traen acá para que el panel
    # de personal dado de baja muestre en una sola línea el motivo y quién
    # la registró, sin tener que abrir cada ficha.
    #
    # Sin `store`: es información de consulta de un puñado de registros, y
    # almacenarla obligaría a mantenerla sincronizada con el histórico.
    # ------------------------------------------------------------------
    offboard_ids = fields.One2many(
        'hr.employee.offboard', 'employee_id', string='Registros de baja')
    offboard_reason = fields.Char(
        string='Motivo de la baja', compute='_compute_offboard_info')
    offboard_user_id = fields.Many2one(
        'res.users', string='Dado de baja por',
        compute='_compute_offboard_info')
    offboard_note = fields.Text(
        string='Observaciones de la baja', compute='_compute_offboard_info')

    #listado de solicitudes de edicion
    edit_request_ids = fields.One2many(
        'hr.employee.edit.request',
        'employee_id',
        string="Solicitudes de Edición"
    )
    #estado del emple
    state = fields.Selection([
        ('draft', 'Borrador'),
        ('confirmed', 'Confirmado'),
        ('active', 'Activo'),
        ('inactive', 'Baja')
    ], string='Estado', default='draft', tracking=True)
    # `employee_type` ya no se redefine acá: en Odoo 19 vive en hr.version y
    # el valor 'eventual' se agrega en models/hr_version.py. El empleado lo
    # sigue leyendo, escribiendo y filtrando por delegación.
    type_shift = fields.Selection([
        ('day', 'Turno Día'),
        ('night', 'Turno Noche'),
    ], string='Tipo de Turno', default='day', tracking=True)

    # Un código por establecimiento: quien ficha en los dos lugares tiene uno
    # distinto en cada lector, porque son equipos y padrones separados
    # (Lavalle es ZKTeco y Depósito es Dahua). Los dos se vacían al dar de
    # baja al empleado.
    id_lavalle = fields.Char(
        string='ID Lector Lavalle',
        tracking=True,
        help='Código con el que el lector de Lavalle identifica a la persona.',
    )
    id_deposito = fields.Char(
        string='ID Lector Depósito',
        tracking=True,
        help='Código con el que el lector de Depósito identifica a la '
             'persona. Si el turno es noche viene con la N adelante.',
    )

    # Campo viejo, de cuando había un solo lector por persona. Queda definido
    # para que la función de migración pueda leerlo; una vez repartido entre
    # los dos campos de arriba se vacía y no se usa más para resolver marcas.
    id_lector = fields.Char(string='ID del Lector (anterior)', tracking=True)
    #AGREGAR HORARIO LABORAL RELACIONADO
    work_schedule_id = fields.Many2one('hr.work.schedule', string='Horario Laboral', tracking=True)

    work_site_id = fields.Many2one(
        'hr.work.site',
        string='Establecimiento',
        tracking=True,
        ondelete='set null',
    )

    work_site_ids = fields.Many2many(
        'hr.work.site',
        'hr_employee_work_site_rel',
        'employee_id',
        'site_id',
        string='Establecimientos Asignados'
    )

    work_site_code = fields.Char(
        related='work_site_id.code',
        string='Código Establecimiento',
        store=True,
        help='Código del establecimiento (LV, DEP). Se usa para separar y '
             'colorear los listados de personal por sede.'
    )

    work_area_id = fields.Many2one('hr.work.area', string='Área habitual', tracking=True, ondelete='set null')

    marked_today = fields.Boolean(
        string='Marcó hoy',
        compute='_compute_marked_today',
        search='_search_marked_today',
        help='Si tiene alguna asistencia con entrada del día de hoy. No se '
             'almacena: se calcula contra las marcas en el momento.',
    )

    # Estado de licencia del día. Sirve para que el resumen de asistencias y
    # los listados de "Sin marcar hoy" no reclamen a quien está de licencia,
    # y para mostrar el motivo al lado del nombre.
    on_leave_today = fields.Boolean(
        string='De licencia hoy',
        compute='_compute_current_license',
        search='_search_on_leave_today',
        help='Si tiene una licencia APROBADA que cubre el día de hoy.',
    )
    current_license_id = fields.Many2one(
        'hr.license',
        string='Licencia vigente',
        compute='_compute_current_license',
    )
    absence_reason_today = fields.Char(
        string='Motivo de ausencia',
        compute='_compute_current_license',
        help='Licencia o permiso del día con su motivo, para saber de un '
             'vistazo por qué la persona no está o por qué no cumple la '
             'jornada completa.',
    )

    # Permiso del día: llegada tarde justificada, salida anticipada, salida
    # y regreso, o día completo justificado. Se separa de la licencia porque
    # en los parciales la persona SÍ vino.
    on_permit_today = fields.Boolean(
        string='Con permiso hoy',
        compute='_compute_current_license',
        search='_search_on_permit_today',
        help='Si tiene algún permiso cargado para el día de hoy.',
    )
    absent_all_day_today = fields.Boolean(
        string='Ausente todo el día',
        compute='_compute_current_license',
        search='_search_absent_all_day_today',
        help='Licencia aprobada vigente o permiso de día completo: hoy no '
             'se lo espera, no corresponde reclamarle la marca.',
    )

    # Dos campos sobre el mismo modelo, cada uno con su dominio: así cada
    # página de la ficha muestra lo suyo sin que se mezclen. Solo los ve el
    # Administrador de RRHH, que es el único con permiso sobre el modelo.
    legajo_ids = fields.One2many(
        'hr.employee.document',
        'employee_id',
        string='Legajo',
        domain=[('type', '=', 'legajo')],
    )
    disciplina_ids = fields.One2many(
        'hr.employee.document',
        'employee_id',
        string='Conducta disciplinaria',
        domain=[('type', '=', 'disciplina')],
    )
    manager_area_id = fields.Many2one(
        'hr.employee', string='Jefe de Área', tracking=True,
        domain="[('state', '!=', 'inactive')]", ondelete='set null')
    hr_manager_id = fields.Many2one('hr.manager', string='Gerente', tracking=True, ondelete='set null')

    def _get_main_work_site(self):
        """Establecimiento de referencia del empleado.

        Se usa el establecimiento principal y, si no está cargado, el
        primero de los establecimientos asignados.
        """
        self.ensure_one()

        return self.work_site_id or self.work_site_ids[:1]

    # Odoo 19 ya no lee `_sql_constraints`. Cada atributo se llama como la
    # restricción vieja para que en la base conserve su nombre
    # (`hr_employee_unique_dni`, etc.).
    _unique_dni = models.Constraint(
        'UNIQUE(dni)', 'El DNI debe ser único por empleado.')
    _unique_cuil = models.Constraint(
        'UNIQUE(cuil)', 'El CUIL debe ser único por empleado.')
    _unique_cbu = models.Constraint(
        'UNIQUE(cbu)', 'El CBU debe ser único por empleado.')
    _unique_alias = models.Constraint(
        'UNIQUE(alias)', 'El Alias debe ser único por empleado.')
    _unique_account = models.Constraint(
        'UNIQUE(nro_account)', 'El Número de Cuenta debe ser único por empleado.')
    
    @api.depends('salary_ids.real_salary', 'salary_ids.date', 'salary_ids.state')
    def _compute_current_wage(self):
        for rec in self:
            # Último salario CONFIRMADO por fecha. Antes tomaba el último sin
            # mirar el estado, así que un borrador o un ajuste cancelado
            # pisaba el sueldo vigente.
            confirmed = rec.salary_ids.filtered(
                lambda s: s.state == 'confirmed' and s.date
            )

            if confirmed:
                rec.current_wage = max(confirmed, key=lambda s: s.date).real_salary
            else:
                rec.current_wage = 0.0

    @api.depends('salary_ids.real_salary', 'salary_ids.date')
    def _compute_total_percentage_increase(self):
        for rec in self:
            salaries = rec.salary_ids.sorted(key=lambda s: s.date)
            if len(salaries) >= 2 and salaries[0].real_salary:
                rec.total_percentage_increase = ((salaries[-1].real_salary - salaries[0].real_salary) / salaries[0].real_salary) * 100
            else:
                rec.total_percentage_increase = 0.0

    @api.depends('license_ids')
    def _compute_license_count(self):
        for employee in self:
            employee.license_count = len(employee.license_ids)

    @api.depends('offboard_ids')
    def _compute_offboard_info(self):
        """Datos de la última baja registrada de cada empleado.

        Se lee el histórico con `sudo`: el panel de bajas lo mira RRHH, que
        no necesariamente tiene permiso sobre ese modelo, y sin esto la
        lista entera fallaría al calcular la columna.
        """
        Offboard = self.env['hr.employee.offboard'].sudo()

        etiquetas = dict(
            Offboard._fields['reason']._description_selection(self.env))

        ultima = {}

        if self.ids:
            # Ascendente y pisando: queda la más reciente de cada empleado.
            for baja in Offboard.search(
                    [('employee_id', 'in', self.ids)],
                    order='date asc, id asc'):
                ultima[baja.employee_id.id] = baja

        for record in self:
            baja = ultima.get(record.id)

            record.offboard_reason = (
                etiquetas.get(baja.reason, baja.reason) if baja else False)
            record.offboard_user_id = baja.user_id if baja else False
            record.offboard_note = baja.description if baja else False

    @api.depends('absence_ids')
    def _compute_absence_count(self):
        # `_read_group` y no `len(absence_ids)`: en un listado de empleados
        # leer el One2many de cada uno trae todos los permisos de todos.
        conteo = {
            empleado.id: cantidad
            for empleado, cantidad in self.env['hr.absence'].sudo()._read_group(
                [('employee_id', 'in', self.ids)],
                ['employee_id'], ['__count'])
        }

        for employee in self:
            employee.absence_count = conteo.get(employee.id, 0)

    def _employees_marked_today(self):
        """Ids de los que ya tienen una marca de entrada de hoy.

        Se apoya en `check_in_date`, que es el día LOCAL de la entrada. Un
        filtro sobre `check_in` compararía en UTC y con las 3 horas de
        diferencia el turno noche caería en el día equivocado.
        """
        hoy = fields.Date.context_today(self)

        return self.env['hr.attendance'].sudo().search(
            [('check_in_date', '=', hoy)]).mapped('employee_id').ids

    @api.depends_context('uid')
    def _compute_marked_today(self):
        marcaron = self._employees_marked_today()

        for record in self:
            record.marked_today = record.id in marcaron

    def _search_marked_today(self, operator, value):
        if operator not in ('=', '!='):
            raise ValidationError('Filtro no soportado sobre "Marcó hoy".')

        marcaron = self._employees_marked_today()
        positivo = (operator == '=') == bool(value)

        return [('id', 'in' if positivo else 'not in', marcaron)]

    # ------------------------------------------------------------------
    # Licencia vigente
    # ------------------------------------------------------------------
    @api.model
    def _licenses_covering(self, local_date, employee_ids=None):
        """Empleado -> licencia aprobada que le cubre ese día.

        Si hay más de una vigente se queda con la que arrancó último, que
        es la que se cargó sabiendo de la anterior.
        """
        domain = [
            ('employee_id', '!=', False),
            ('state', '=', 'approved'),
            ('start_date', '<=', local_date),
            ('end_date', '>=', local_date),
        ]

        if employee_ids is not None:
            domain.append(('employee_id', 'in', list(employee_ids)))

        licencias = self.env['hr.license'].sudo().search(
            domain, order='start_date asc, id asc')

        return {lic.employee_id.id: lic for lic in licencias}

    @api.model
    def _permits_by_employee(self, local_date, employee_ids=None):
        """Empleado -> permisos cargados para ese día."""
        domain = [('date', '=', local_date)]

        if employee_ids is not None:
            domain.append(('employee_id', 'in', list(employee_ids)))

        Absence = self.env['hr.absence'].sudo()
        resultado = {}

        for permiso in Absence.search(domain, order='id asc'):
            clave = permiso.employee_id.id
            resultado[clave] = resultado.get(clave, Absence) | permiso

        return resultado

    @api.depends_context('uid')
    def _compute_current_license(self):
        hoy = fields.Date.context_today(self)
        vigentes = self._licenses_covering(hoy, employee_ids=self.ids)
        permisos = self._permits_by_employee(hoy, employee_ids=self.ids)

        for record in self:
            licencia = vigentes.get(record.id)
            del_dia = permisos.get(record.id)

            record.current_license_id = licencia or False
            record.on_leave_today = bool(licencia)
            record.on_permit_today = bool(del_dia)

            # No se lo espera si tiene licencia vigente o si el permiso es
            # de día completo. Con un permiso parcial sí viene a trabajar.
            record.absent_all_day_today = bool(licencia) or any(
                p.absence_type == 'full_day' for p in del_dia or []
            )

            motivos = []

            if licencia:
                motivos.append(licencia._absence_label())

            if del_dia:
                motivos.extend(del_dia.mapped('absence_label'))

            record.absence_reason_today = ' | '.join(motivos) or False

    def _search_on_leave_today(self, operator, value):
        if operator not in ('=', '!='):
            raise ValidationError(
                'Filtro no soportado sobre "De licencia hoy".')

        con_licencia = list(
            self._licenses_covering(fields.Date.context_today(self)))
        positivo = (operator == '=') == bool(value)

        return [('id', 'in' if positivo else 'not in', con_licencia)]

    def _search_on_permit_today(self, operator, value):
        if operator not in ('=', '!='):
            raise ValidationError(
                'Filtro no soportado sobre "Con permiso hoy".')

        con_permiso = list(
            self._permits_by_employee(fields.Date.context_today(self)))
        positivo = (operator == '=') == bool(value)

        return [('id', 'in' if positivo else 'not in', con_permiso)]

    def _search_absent_all_day_today(self, operator, value):
        if operator not in ('=', '!='):
            raise ValidationError(
                'Filtro no soportado sobre "Ausente todo el día".')

        hoy = fields.Date.context_today(self)

        ausentes = set(self._licenses_covering(hoy))
        ausentes.update(
            empleado
            for empleado, permisos in self._permits_by_employee(hoy).items()
            if any(p.absence_type == 'full_day' for p in permisos)
        )

        positivo = (operator == '=') == bool(value)

        return [('id', 'in' if positivo else 'not in', list(ausentes))]

    @api.constrains('dni', 'state')
    def _check_dni_required(self):
        """El DNI es obligatorio salvo en los dados de baja.

        La baja lo vacía a propósito para liberar la clave única, así que la
        obligatoriedad no puede vivir en `required=True` del campo.

        Excepción: el empleado creado desde el usuario (botón «Crear
        empleado» o usuario con «crear empleado» tildado, ver
        models/res_users.py) nace sin DNI. Se completa después en la ficha
        del empleado, que lo exige al guardar (`required` en la vista).
        """
        if self.env.context.get('hr_enhancement_dni_optional'):
            return
        for record in self:
            if record.state != 'inactive' and not record.dni:
                raise ValidationError(
                    'El DNI es obligatorio mientras el empleado no esté dado '
                    'de baja (%s).' % (record.name or 'empleado nuevo')
                )

    @api.constrains('id_lavalle', 'id_deposito')
    def _check_reader_code_unique(self):
        """Un código no puede repetirse dentro del MISMO lector.

        La unicidad es por columna, no cruzada: Lavalle y Depósito son
        equipos distintos con padrones propios, así que el mismo número
        puede identificar a una persona en uno y a otra en el otro. Eso es
        válido y por eso la marca se resuelve mirando solo el campo del
        lector del que llegó.

        Lo que no puede pasar es que dos fichas tengan el mismo código en el
        mismo lector: ahí la marca entra en la que aparezca primero y la
        asistencia queda en la persona equivocada.
        """
        labels = {'id_lavalle': 'Lavalle', 'id_deposito': 'Depósito'}

        for record in self:
            for field, label in labels.items():
                code = record[field]

                if not code:
                    continue

                other = self.with_context(active_test=False).search(
                    [('id', '!=', record.id), (field, '=', code)], limit=1)

                if other:
                    raise ValidationError(
                        'El ID %s del lector de %s ya está cargado en la '
                        'ficha de %s. Dentro del mismo lector el código no '
                        'puede repetirse: la marca entraría en el que '
                        'aparezca primero.' % (code, label, other.name)
                    )

    @api.constrains('digital_signature', 'digital_signature_name')
    def _check_signature_is_png(self):
        for rec in self:
            if rec.digital_signature and rec.digital_signature_name:
                if not rec.digital_signature_name.lower().endswith('.png'):
                    raise ValidationError("La firma digital debe ser un archivo PNG (.png).")
                
    def action_request_edit(self, *args, **kwargs):
        for rec in self:
            pending = rec.env['hr.employee.edit.request'].search([
                ('employee_id', '=', rec.id),
                ('state', '=', 'pending')
            ], limit=1)
            # Si no hay solicitudes pendientes, crea una nueva
            # Esto evita duplicados en el mismo día
            if not pending:
                rec.env['hr.employee.edit.request'].create({
                    'employee_id': rec.id,
                    'user_id': rec.user_id.id,
                    'request_date': fields.Date.today(),
                    'reason': 'Editar Información del empleado',
                })
                rec.message_post(body="¡Solicitud de Modificar Empleado enviada con éxito!")
            else:
                raise ValidationError("Ya existe una solicitud pendiente. Por favor, espera a que sea procesada antes de enviar otra solicitud.")

    # ==================================================================
    # Circuito de estados: Borrador -> Confirmado -> Activo -> Baja
    #
    # Las validaciones van en los métodos y no solo en los attrs de los
    # botones: los attrs son la interfaz, cualquiera con acceso puede
    # llamar al método por RPC y saltearse el circuito.
    # ==================================================================
    def action_confirm(self, *args, **kwargs):
        for record in self:
            if record.state != 'draft':
                raise UserError(
                    'Solo se puede confirmar un empleado en estado Borrador. '
                    '%s está en estado "%s".'
                    % (record.name, record._state_label())
                )
            record.state = 'confirmed'

    def action_set_active(self, *args, **kwargs):
        for record in self:
            if record.state != 'confirmed':
                raise UserError('Solo se puede activar un empleado que esté en estado Confirmado.')
            record.state = 'active'

    def action_set_inactive(self, departure_date=None):
        """Da de baja al empleado. Lo usa el asistente de baja."""
        for record in self:
            if record.state == 'inactive':
                raise UserError(
                    '%s ya está dado de baja.' % record.name)

            if record.state not in ('confirmed', 'active'):
                raise UserError(
                    'Solo se puede dar de baja a un empleado Confirmado o '
                    'Activo. %s está en estado "%s".'
                    % (record.name, record._state_label())
                )

            vals = {'state': 'inactive'}

            # La fecha de salida quedaba solo en el histórico de bajas
            if departure_date and not record.salida_date:
                vals['salida_date'] = departure_date

            record.write(vals)

    def write(self, vals):
        res = super().write(vals)

        # El enganche va en `write` y no en `action_set_inactive` porque la
        # baja llega por varios caminos: el asistente individual, el de bajas
        # masivas -que escribe `state` directo- y cualquier llamada por RPC.
        if vals.get('state') == 'inactive':
            self._release_identity_on_offboard()

        return res

    def _release_identity_on_offboard(self):
        """Libera DNI e IDs de lector del empleado dado de baja.

        Los dos son claves únicas. Mientras sigan ocupados por la ficha vieja,
        el reingreso de esa persona no se puede cargar y una marca del lector
        sigue cayendo en un empleado que ya no trabaja. Antes de borrarlos se
        anotan en el chatter, que es el único lugar donde después se pueden
        consultar.
        """
        for record in self:
            codes = [c for c in (record.id_lavalle, record.id_deposito,
                                 record.id_lector) if c]

            if not (record.dni or codes):
                continue

            record.message_post(body=(
                'Baja: se liberaron los identificadores. '
                'DNI: %s | IDs de lector: %s'
                % (record.dni or 'sin cargar', ', '.join(codes) or 'ninguno')
            ))

            # `False` y no cadena vacía: la unicidad se apoya en que el valor
            # quede NULL, y en Postgres dos NULL no chocan entre sí.
            record.write({
                'dni': False,
                'id_lavalle': False,
                'id_deposito': False,
                'id_lector': False,
            })

    @api.model
    def _migrate_id_lector_to_sites(self):
        """Copia el `id_lector` viejo al campo de la sede que corresponda.

        COPIA, no mueve: `id_lector` queda con su valor original. Es el
        respaldo del dato mientras la migración no esté validada, y sin él no
        habría con qué rehacerla si el reparto por sede salió mal.

        Por eso el "corre una sola vez" no puede apoyarse en que el origen
        quede vacío: se marca en `ir.config_parameter` y las actualizaciones
        siguientes salen sin hacer nada. Para volver a correrla, hay que
        borrar ese parámetro en Ajustes > Técnico > Parámetros del sistema.

        El destino sale del establecimiento del empleado. El que no lo tenga
        cargado va a Depósito: el conector de Lavalle no da de alta empleados
        en Odoo (`"odoo": false` en su configuración), así que los códigos
        que hay hoy vienen de los lectores de Depósito.
        """
        params = self.env['ir.config_parameter'].sudo()

        if params.get_param(self.ID_LECTOR_MIGRATION_PARAM):
            return

        Employee = self.with_context(active_test=False)

        self._recover_cleared_id_lector(Employee)

        for employee in Employee.search([('id_lector', '!=', False)]):
            code = (employee.id_lector or '').strip()

            if not code:
                continue

            field = ('id_lavalle'
                     if (employee.work_site_id.code or '').upper() == 'LV'
                     else 'id_deposito')

            if employee[field] == code:
                continue

            # Hoy no hay unicidad sobre `id_lector`, así que puede haber dos
            # fichas con el mismo código. Se mira solo el campo de destino,
            # igual que la validación: que el número esté en el otro lector
            # no molesta, son padrones separados. Se deja anotado en el log
            # en vez de cortar la actualización.
            duplicated = Employee.search(
                [('id', '!=', employee.id), (field, '=', code)], limit=1)

            if duplicated:
                _logger.warning(
                    'ID de lector duplicado al migrar: %s ya está en %s '
                    'para el lector de %s, el empleado %s (id %s) queda sin '
                    'lector.',
                    code, duplicated.name,
                    'Lavalle' if field == 'id_lavalle' else 'Depósito',
                    employee.name, employee.id)
                continue

            employee[field] = code

        params.set_param(self.ID_LECTOR_MIGRATION_PARAM, '1')

    @api.model
    def _recover_cleared_id_lector(self, Employee):
        """Devuelve el `id_lector` que vació la primera versión de la migración.

        Aquella pasada copiaba el código al campo por sede y después vaciaba
        el origen, así que el dato no se perdió: sigue en `id_lavalle` o en
        `id_deposito` y desde ahí se puede reponer. Va acá adentro y no como
        script aparte porque corre bajo la misma marca de una sola pasada: en
        una base donde la migración nunca corrió no encuentra nada que hacer.
        """
        cleared = Employee.search([
            ('id_lector', '=', False),
            '|', ('id_lavalle', '!=', False), ('id_deposito', '!=', False),
        ])

        for employee in cleared:
            employee.id_lector = employee.id_lavalle or employee.id_deposito

        if cleared:
            _logger.info(
                'Se repuso el ID de lector original en %s empleados.',
                len(cleared))

    def _state_label(self):
        self.ensure_one()

        return dict(self._fields['state'].selection).get(self.state, self.state)
            
    def action_view_org_chart(self):
        """Abre el organigrama posicionado en este empleado.

        Se acota al establecimiento del empleado para que abra el mismo
        organigrama que se ve desde el menú. Si no tiene sede cargada, se
        abre sin filtro para poder ubicarlo igual.
        """
        self.ensure_one()

        if self.employee_type == 'eventual':
            raise UserError(
                'Los eventuales no se dibujan en el organigrama: rotan y no '
                'ocupan una posición fija en la estructura. En el panel se '
                'muestra el total de eventuales activos.'
            )

        context = dict(self.env.context, focus_employee_id=self.id)

        if self.work_site_id.code:
            context['org_chart_site_code'] = self.work_site_id.code

        return {
            'type': 'ir.actions.client',
            'tag': 'hr_org_chart_panel',
            'name': 'Organigrama',
            'target': 'current',
            'context': context,
        }

    @api.model
    def action_open_my_profile(self):
        """Abre la ficha del empleado vinculado al usuario que la pide.

        Sirve al menú "Mi Ficha": una acción de ventana con view_mode form
        y sin res_id abriría un formulario en blanco.
        """
        employee = self.search([('user_id', '=', self.env.uid)], limit=1)

        action = self.env['ir.actions.act_window']._for_xml_id(
            'hr_enhancement.action_hr_employee_self')

        if not employee:
            raise UserError(
                'Tu usuario todavía no está vinculado a un legajo de '
                'empleado. Pedile a RRHH que haga la vinculación.'
            )

        action['res_id'] = employee.id
        action['views'] = [(
            self.env.ref('hr_enhancement.view_hr_employee_form_self').id,
            'form',
        )]

        return action

    def action_view_my_licenses(self):
        """Licencias de la ficha que se está mirando.

        El filtro va contra ESTE empleado y no contra el usuario conectado:
        con `user_id = env.user`, RRHH abría la ficha de otra persona y el
        botón le mostraba sus propias licencias. En la ficha personal el
        resultado es el mismo, porque ahí el empleado es el usuario.
        """
        self.ensure_one()

        result = self.env['ir.actions.act_window']._for_xml_id(
            'hr_enhancement.action_my_licenses')

        result['domain'] = [('employee_id', '=', self.id)]
        result['context'] = {
            'hr_license_self': self.user_id.id == self.env.uid,
            'default_employee_id': self.id,
        }
        result['view_mode'] = 'list,form'

        return result

    def action_view_absences(self):
        """Permisos y ausencias parciales de la ficha que se está mirando."""
        self.ensure_one()

        result = self.env['ir.actions.act_window']._for_xml_id(
            'hr_enhancement.action_hr_absence')

        result['domain'] = [('employee_id', '=', self.id)]
        result['context'] = {'default_employee_id': self.id}

        return result


    @api.ondelete(at_uninstall=False)
    def _check_employee_records(self):
        """
            Verifica si el empleado tiene licencias asociadas antes de eliminar
        """
        for employee in self:
            license_count = self.env['hr.license'].search_count([
                ('employee_id', '=', employee.id)
            ])
            if license_count > 0:
                raise ValidationError((
                    "No se puede eliminar el empleado %s porque tiene %d licencias asociadas. "
                    "Por favor, elimine primero las licencias antes de continuar."
                ) % (employee.name, license_count))

    def unlink(self):
        """
            Sobreescribe el método unlink para validar licencias antes de eliminar
        """
        self._check_employee_records()
        return super(HrEmployee, self).unlink()
    
    def show_employee_type(self):
        self.ensure_one()
        employee_type = dict(self._fields['employee_type'].selection).get(self.employee_type, 'No definido')
        message = f"El tipo de empleado es: {employee_type}"
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Tipo de Empleado',
                'message': message,
                'type': 'info',  # info, warning, danger, success
                'sticky': False,
            }
        }
    
    def show_employee_state(self):
        self.ensure_one()
        state = self.state or 'No definido'
        message = f"El estado del empleado es: {state}"
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Estado del Empleado',
                'message': message,
                'type': 'info',  # info, warning, danger, success
                'sticky': False,
            }
        }
        
    def action_view_my_salary_adjustments(self):
        return {
            'name': 'Ajustes Salariales',
            'type': 'ir.actions.act_window',
            'res_model': 'hr.employee.salary',
            'view_mode': 'list,form',
            'domain': [('employee_id', '=', self.id)],
            'context': {'default_employee_id': self.id},
        }
        
    def action_horario_laboral_administrativo(self):
        self.ensure_one()
        self.work_schedule_id = 2 # Asignar el horario laboral Administrativo (ID 2)
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Horario Laboral Asignado',
                'message': 'Se ha asignado el horario laboral Administrativo.',
                'type': 'success',
                'sticky': False,
            }
        }
    
    def action_horario_laboral_operativo(self):
        self.ensure_one()
        self.work_schedule_id = 3 # Asignar el horario laboral por defecto (ID 3)
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Horario Laboral Asignado',
                'message': 'Se ha asignado el horario laboral Operativo.',
                'type': 'success',
                'sticky': False,
            }
        }
    
    def action_horario_laboral_lavalle(self):
        """Asigna el horario laboral de Lavalle a los empleados elegidos.

        Sin `ensure_one()`: se publica como acción de lista, así que tiene
        que aceptar una selección de varios.

        El ID sale de la constante de arriba. Es un ID de base, no un XML
        ID, así que en producción puede ser otro registro: por eso el aviso
        de éxito nombra el horario que quedó asignado, para que se note en
        el momento si no es el que correspondía.
        """
        schedule = self.env['hr.work.schedule'].browse(
            self.LAVALLE_SCHEDULE_ID).exists()

        if not schedule:
            raise UserError(
                'No existe el horario laboral con ID %s, que es el que esta '
                'acción tiene configurado como el de Lavalle. Revise el '
                'horario en Recursos Humanos > Horarios Laborales.'
                % self.LAVALLE_SCHEDULE_ID
            )

        self.write({'work_schedule_id': schedule.id})

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Horario Laboral Asignado',
                'message': 'Se asignó el horario "%s" a %s empleado(s).'
                           % (schedule.name, len(self)),
                'type': 'success',
                'sticky': False,
            }
        }

    def action_horario_laboral_defecto_all(self):
        # Sale del horario marcado por defecto y no de un ID fijo: ahora se
        # pueden cargar varios horarios por tipo, y el ID 3 que estaba
        # escrito acá podía no ser el que correspondía -o no existir.
        schedule = self.env['hr.work.schedule']._get_default_for_type('employee')

        if not schedule:
            raise UserError(
                'No hay ningún horario laboral activo para el tipo Empleado. '
                'Cargue uno y márquelo como horario por defecto.'
            )

        employees = self.search([
            ('employee_type', '=', 'employee'),
            ('state', '!=', 'inactive'),
            ('work_schedule_id', '=', False),
        ])
        employees.write({'work_schedule_id': schedule.id})

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Horarios Laborales Asignados',
                'message': 'Se han asignado los horarios laborales por defecto.',
                'type': 'success',
                'sticky': False,
            }
        }
    
    #Colocar turno Dia        
    def action_type_shift_day(self):
        self.ensure_one()
        self.type_shift = 'day' # Asignar turno Día
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Turno Asignado',
                'message': 'Se ha asignado el turno Diurno.',
                'type': 'success',
                'sticky': False,
            }
        }
        
    def action_draft(self):
        """Revierte una confirmación.

        Solo desde Confirmado: volver a Borrador reabre para edición el
        nombre, el DNI, el CUIL y los datos bancarios, que los attrs del
        formulario bloquean fuera de ese estado. Hacerlo sobre un empleado
        activo o dado de baja es abrir la ficha entera sin dejar rastro.
        """
        for record in self:
            record.state = 'draft'
        
    def action_type_shift_night(self):
        self.ensure_one()
        self.type_shift = 'night' # Asignar turno Noche
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Turno Asignado',
                'message': 'Se ha asignado el turno Nocturno.',
                'type': 'success',
                'sticky': False,
            }
        }   