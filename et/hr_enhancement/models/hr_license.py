import logging

from datetime import datetime, time, timedelta

from markupsafe import Markup

from odoo import models, fields, api, _
from odoo.exceptions import ValidationError, UserError

_logger = logging.getLogger(__name__)


def _nl2br(texto):
    """Texto libre -> HTML seguro, con los saltos de línea como <br/>.

    Odoo 19 escapa el cuerpo de `message_post` cuando llega como str, así
    que los avisos se arman con `Markup`: escapa lo que se le interpola y
    el `<br/>` de unión ya es HTML.
    """
    return Markup('<br/>').join((texto or '').split('\n'))

# Quién puede cargar una licencia a nombre de OTRA persona y aprobarla.
# Un empleado común solo puede pedir la suya.
LICENSE_MANAGER_GROUPS = (
    'hr_enhancement.group_hr_supervisor',
    'hr_enhancement.group_hr_administrador',
)

# Campos que, si cambian, obligan a rehacer las ausencias generadas: son los
# que definen a quién, cuándo y por qué se le justificaron los días.
ABSENCE_TRIGGER_FIELDS = {
    'state', 'employee_id', 'start_date', 'end_date', 'license_type_id',
    'reason',
}


class hrLicense(models.Model):
    _name = 'hr.license'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _description = 'Licencia del Empleado'
    _order = 'start_date desc, id desc'

    description = fields.Text('Descripción', tracking=True)
    # Sin el dominio el desplegable listaba también a los dados de baja: la
    # baja no archiva al empleado, solo le cambia el estado. Las licencias
    # ya cargadas de quien después se fue se siguen viendo, porque el
    # dominio filtra la búsqueda y no los valores guardados.
    employee_id = fields.Many2one(
        'hr.employee', string="Empleado",
        domain="[('state', '!=', 'inactive')]", tracking=True)
    employee_name = fields.Char(string="Nombre del Empleado", store=True, readonly=True)
    work_area_id = fields.Many2one('hr.work.area', string='Área de trabajo', ondelete='set null', tracking=True)
    work_site_id = fields.Many2one('hr.work.site', string='Establecimiento', ondelete='set null', tracking=True)
    requested_date = fields.Datetime('Fecha solicitada', default=lambda self: fields.Datetime.now())
    start_date = fields.Date('Fecha Inicio', required=True, default=fields.Date.today, tracking=True)
    end_date = fields.Date('Fecha Fin', store=True, default=fields.Date.today, tracking=True)
    days_qty = fields.Integer('Cantidad de días', default=0, compute='_compute_days_qty', required=True, readonly=True, tracking=True, store=True)
    license_type_id = fields.Many2one('hr.license.type', string='Tipo de Licencia', domain="[('active', '=', True)]", required=True, tracking=True)
    # Lo define el tipo: hay licencias que sin el certificado no existen
    # (enfermedad, ART) y otras que no necesitan papel (vacaciones).
    document_required = fields.Boolean(
        related='license_type_id.document_required',
        string='Requiere documento',
        readonly=True)
    reason = fields.Char('Motivo', tracking=True)
    state = fields.Selection(selection=[
        ('draft', 'Borrador'),
        ('pending', 'Pendiente de Aprobación'),
        ('approved', 'Aprobado'),
        ('rejected', 'Rechazado'),
    ], string='Estado', required=True, default='draft', tracking=True)
    approver_id = fields.Many2one('res.users', string="Aprobador")
    approver_date = fields.Datetime('Fecha de Aprobación')
    reject_id = fields.Many2one('res.users', string="Rechazador")
    reject_date = fields.Datetime('Fecha de Rechazo')
    document = fields.Binary('Documento de Licencia', tracking=True)
    document_name = fields.Char('Nombre del Documento', tracking=True)

    # Ausencias generadas por esta licencia. Se crean al aprobar y se borran
    # solas si la licencia se rechaza o se elimina (ondelete='cascade').
    attendance_ids = fields.One2many(
        'hr.attendance', 'license_id', string='Ausencias generadas')
    attendance_count = fields.Integer(
        string='Días justificados', compute='_compute_attendance_count')

    # Solo para los `attrs` de la vista: decide si el campo Empleado se puede
    # tocar. La restricción de verdad la aplican `_check_employee_allowed` y
    # las reglas de registro, porque los attrs son interfaz y cualquiera con
    # acceso puede llamar al modelo por RPC.
    # El `default` además del `compute` es a propósito: así el valor ya viaja
    # en el `default_get` del registro nuevo y el campo Empleado nunca queda
    # de solo lectura porque el cálculo no llegó a tiempo al cliente.
    can_manage_others = fields.Boolean(
        string='Puede cargar para otros',
        compute='_compute_can_manage_others',
        default=lambda self: self._is_license_manager())


    #CAMPOS PARA UNA LICENCIA DE TIPO LICENCIA POR ART
    art_case_number = fields.Char('N° Siniestro ART')
    art_type = fields.Selection([
        ('work', 'Accidente de trabajo'),
        ('initinere', 'Accidente in itinere'),
        ('prof_disease', 'Enfermedad profesional'),
    ], string='Tipo de Siniestro')
    art_date = fields.Date('Fecha del Siniestro')
    art_diagnosis = fields.Char('Diagnóstico Médico')
    alta_afip = fields.Date('Fecha de Alta Médica/AFIP')
    art_company = fields.Char('Nombre de la ART')
    
    

    @api.model
    def default_get(self, fields):
        """Prellena el empleado solo cuando la licencia es del que la carga.

        Un Supervisor/Administrador casi siempre está cargando la licencia de
        OTRA persona -la que se la vino a pedir-, así que prellenar con su
        propio legajo lo obligaba a corregirlo cada vez y, si no se daba
        cuenta, la licencia quedaba a su nombre.

        Por eso el campo arranca vacío para ellos, salvo en "Mis Licencias",
        que pasa `hr_license_self` en el contexto justamente para decir que
        ahí la licencia sí es propia. Para un empleado común se prellena
        siempre: es lo único que puede cargar.
        """
        res = super().default_get(fields)

        propia = (
            self.env.context.get('hr_license_self')
            or not self._is_license_manager()
        )

        if not propia:
            return res

        employee = self.env['hr.employee'].search(
            [('user_id', '=', self.env.uid)], limit=1)

        if employee:
            res['employee_id'] = employee.id
            res['employee_name'] = employee.name or ''
            res['work_area_id'] = employee.work_area_id.id or False
            res['work_site_id'] = employee._get_main_work_site().id or False

        return res

    @api.onchange('employee_id')
    def _onchange_employee_id(self):
        """Al elegir a la persona se traen su área y su establecimiento.

        El establecimiento define a qué grupo se le notifica la solicitud,
        así que cargando por otro tiene que seguir al empleado elegido y no
        quedarse con el de quien está cargando.
        """
        for record in self:
            if not record.employee_id:
                continue

            record.employee_name = record.employee_id.name or ''
            record.work_area_id = record.employee_id.work_area_id
            record.work_site_id = record.employee_id._get_main_work_site()


    @api.constrains('employee_id', 'employee_name')
    def _check_employee_identification(self):
        for record in self:
            if not record.employee_id and not (record.employee_name or '').strip():
                raise ValidationError(
                    'Debe seleccionar un empleado o ingresar su nombre.'
                )

    # ==================================================================
    # QUIÉN PUEDE CARGAR Y APROBAR
    #
    # Supervisor de RR.HH. para arriba: para sí mismo y para cualquiera.
    # El resto: solo la propia.
    # ==================================================================
    @api.model
    def _is_license_manager(self):
        """El usuario conectado puede manejar licencias de terceros."""
        return self.env.su or any(
            self.env.user.has_group(group)
            for group in LICENSE_MANAGER_GROUPS
        )

    # El `depends` sobre `employee_id` no es porque el valor dependa de él:
    # es para que el onchange del formulario lo devuelva siempre calculado.
    # Un compute sin ninguna dependencia puede llegar en False al cliente en
    # un registro nuevo, y ahí el campo Empleado quedaba de solo lectura
    # justo para quien sí puede cambiarlo.
    @api.depends('employee_id')
    @api.depends_context('uid')
    def _compute_can_manage_others(self):
        puede = self._is_license_manager()

        for record in self:
            record.can_manage_others = puede

    @api.model
    def _own_employee(self):
        return self.env['hr.employee'].sudo().search(
            [('user_id', '=', self.env.uid)], limit=1)

    def _check_employee_allowed(self, employee_id):
        """Un empleado común solo puede cargar la licencia propia."""
        if self._is_license_manager() or not employee_id:
            return

        propio = self._own_employee()

        if not propio:
            raise UserError(
                'Tu usuario no tiene una ficha de empleado asociada, así que '
                'no podés cargar licencias. Avisale a RR.HH.'
            )

        if employee_id != propio.id:
            raise UserError(
                'Solo podés cargar licencias a tu nombre. Para hacerlo por '
                'otra persona hace falta ser Supervisor o Administrador de '
                'RR.HH.'
            )

    def _check_can_decide(self):
        """Aprobar o rechazar es potestad de Supervisor/Administrador."""
        if not self._is_license_manager():
            raise UserError(
                'Solo un Supervisor o un Administrador de RR.HH. puede '
                'aprobar o rechazar una licencia.'
            )

    def _check_document(self):
        """El respaldo, cuando el tipo de licencia lo exige.

        Se valida en los botones y no con un `constrains`: una solicitud del
        portal puede entrar sin adjunto -la persona lo trae en papel al día
        siguiente- y tiene que poder quedar registrada igual. Lo que no
        puede es confirmarse ni aprobarse sin el papel.
        """
        for record in self:
            if record.document_required and not record.document:
                raise UserError(
                    'La licencia de tipo "%s" necesita el documento de '
                    'respaldo adjunto (certificado, acta, constancia). '
                    'Adjuntalo antes de continuar.'
                    % (record.license_type_id.name or '')
                )

    @api.depends('attendance_ids')
    def _compute_attendance_count(self):
        for record in self:
            record.attendance_count = len(record.attendance_ids)


    # ============NOTIFICACIONES=============
    def _get_notification_partners(self):
        """Destinatarios del aviso de la licencia.

        - Con establecimiento: solo el grupo de ese establecimiento.
        - Sin establecimiento (solicitud del portal en la que no se
          vinculó un empleado): los grupos de todos los establecimientos.
        - Si ningún establecimiento tiene grupo configurado, se mantiene
          el comportamiento anterior: administradores de RRHH.
        """
        self.ensure_one()

        groups = self.work_site_id.notification_group_id

        if not groups:
            groups = self.env['hr.work.site'].sudo().search([
                ('notification_group_id', '!=', False),
            ]).mapped('notification_group_id')

        partners = groups.user_ids.partner_id
        return partners

    def _notify_license_managers(self, subject, body_html):
        """Notifica al grupo que corresponde según el establecimiento."""
        partners = self._get_notification_partners()

        if partners:
            self.message_post(
                subject=subject,
                body=body_html,
                partner_ids=partners.ids,
                subtype_xmlid='mail.mt_comment'
            )

    def _notify_employee(self, subject, body_html):
        """Notifica al empleado (si tiene usuario/partner)."""
        partner = self.employee_id.user_id.partner_id if self.employee_id.user_id else False
        if partner:
            self.message_post(
                subject=subject,
                body=body_html,
                partner_ids=[partner.id],
                subtype_xmlid='mail.mt_comment'
            )
    # ============================================

    
    def action_confirm(self):
        for record in self:
            if record.state != 'draft':
                raise ValidationError('Solo se puede confirmar una licencia en estado Borrador.')

            record._check_document()

            record.state = 'pending'
            
            # Notificar a RRHH
            subject = _("Nueva solicitud de licencia")
            body = Markup(_(
                "<p>El empleado <b>%s</b> solicitó una licencia:</p>"
                "<ul>"
                "<li><b>Tipo:</b> %s</li>"
                "<li><b>Establecimiento:</b> %s</li>"
                "<li><b>Área:</b> %s</li>"
                "<li><b>Período:</b> %s al %s (%s días)</li>"
                "<li><b>Motivo:</b> %s</li>"
                "<li><b>Adjunto:</b> %s</li>"
                "</ul>"
            )) % (
                record.employee_id.name or record.employee_name or '',
                record.license_type_id.name or '',
                record.work_site_id.name or 'Sin especificar',
                record.work_area_id.name or 'Sin especificar',
                record.start_date or '',
                record.end_date or '',
                record.days_qty or 0,
                _nl2br(record.reason),
                record.document_name or 'Sin adjunto',
            )
            record._notify_license_managers(subject, body)

    def action_approve(self):
        self._check_can_decide()

        for record in self:
            if record.state != 'pending':
                raise ValidationError('Solo se puede aprobar una licencia en estado Pendiente.')

            # Vale también para las solicitudes del portal, que entran
            # directo en Pendiente: acá es donde el papel se vuelve exigible.
            record._check_document()

            # Al pasar a 'approved', `write` genera las ausencias del período.
            record.state = 'approved'
            record.approver_id = self.env.user.id
            record.approver_date = fields.Datetime.now()
            
            # Notificar al empleado
            subject = _("Solicitud de licencia aprobada")
            body = Markup(_(
                "<p>Tu solicitud de licencia fue <b>aprobada</b>.</p>"
                "<ul>"
                "<li><b>Tipo:</b> %s</li>"
                "<li><b>Período:</b> %s al %s (%s días)</li>"
                "</ul>"
            )) % (
                record.license_type_id.name or '',
                record.start_date or '',
                record.end_date or '',
                record.days_qty or 0,
            )
            record._notify_employee(subject, body)

    def action_reject(self):
        self._check_can_decide()

        for record in self:
            if record.state != 'pending':
                raise UserError('Solo se puede rechazar una licencia en estado Pendiente.')
            record.state = 'rejected'
            record.reject_id = self.env.user.id
            record.reject_date = fields.Datetime.now()
            
            # Notificar al empleado
            subject = _("Solicitud de licencia rechazada")
            body = Markup(_(
                "<p>Tu solicitud de licencia fue <b>rechazada</b>.</p>"
                "<ul>"
                "<li><b>Tipo:</b> %s</li>"
                "<li><b>Período:</b> %s al %s (%s días)</li>"
                "</ul>"
            )) % (
                record.license_type_id.name or '',
                record.start_date or '',
                record.end_date or '',
                record.days_qty or 0,
            )
            record._notify_employee(subject, body)
            
    @api.depends('start_date', 'end_date')
    def _compute_days_qty(self):
        for record in self:
            if (
                record.start_date
                and record.end_date
                and record.end_date >= record.start_date
            ):
                record.days_qty = (
                    record.end_date - record.start_date
                ).days + 1
            else:
                record.days_qty = 0
                
    @api.constrains('start_date', 'end_date')
    def _check_license_dates(self):
        for record in self:
            if (
                record.start_date
                and record.end_date
                and record.start_date > record.end_date
            ):
                raise ValidationError(
                    'La Fecha de Inicio no debe ser mayor '
                    'a la Fecha Final de la Licencia.'
                )
                
    #================= OVERRIDE CREATE =================
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            employee_id = vals.get('employee_id')

            # El campo Empleado llega readonly en la vista para quien no es
            # Supervisor, pero eso es solo la interfaz: acá se valida de verdad.
            self._check_employee_allowed(employee_id)

            if employee_id:
                employee = self.env['hr.employee'].browse(employee_id).exists()

                if employee:
                    vals['employee_name'] = employee.name

                    # Si no se indicó el área, se toma la habitual del empleado
                    if not vals.get('work_area_id') and employee.work_area_id:
                        vals['work_area_id'] = employee.work_area_id.id

                    # El establecimiento define a qué grupo se notifica
                    if not vals.get('work_site_id'):
                        vals['work_site_id'] = employee._get_main_work_site().id

            elif vals.get('employee_name'):
                # Solicitud cargada desde el portal sin empleado vinculado
                vals['employee_name'] = vals['employee_name'].strip()

        licenses = super().create(vals_list)

        # Una licencia normalmente nace en Borrador, pero una migración o una
        # carga masiva puede traerla ya aprobada.
        licenses.filtered(lambda l: l.state == 'approved')._generate_absences()

        return licenses

    def write(self, vals):
        if 'employee_id' in vals:
            self._check_employee_allowed(vals['employee_id'])

        res = super().write(vals)

        # Las ausencias son un reflejo de la licencia: si cambia el período,
        # la persona, el tipo o el estado, se rehacen. Se pasa por acá y no
        # por cada botón porque el estado también se toca por RPC y desde
        # los asistentes.
        if ABSENCE_TRIGGER_FIELDS & set(vals):
            aprobadas = self.filtered(lambda l: l.state == 'approved')
            (self - aprobadas)._remove_absences()
            aprobadas._generate_absences()

        return res

    # ==================================================================
    # AUSENCIAS GENERADAS POR LA LICENCIA
    #
    # Una licencia aprobada deja una ausencia por cada día laborable que
    # cubre, con `type_income = 'L'`. Así el día no queda como un hueco:
    # el panel de asistencias deja de contarlo en "Sin registro", el cron
    # de faltas no lo pisa con una falta y el motivo queda a la vista en
    # el listado.
    # ==================================================================
    def _motive_text(self):
        """Motivo legible en una línea.

        Se usa el campo Motivo y, si está vacío, la Descripción: las
        licencias cargadas antes de que Motivo estuviera en el formulario
        tienen el porqué escrito ahí.
        """
        self.ensure_one()

        texto = ' '.join((self.reason or self.description or '').split())

        return texto[:150]

    def _absence_label(self):
        """Tipo · motivo. Es el texto que se muestra en los listados."""
        self.ensure_one()

        partes = [self.license_type_id.name or 'Licencia']
        motivo = self._motive_text()

        if motivo:
            partes.append(motivo)

        return ' · '.join(partes)

    def _absence_justification(self):
        """Texto que queda en la ausencia. Mínimo 3 palabras: lo exige
        `_check_justification_min_words` de hr.attendance."""
        self.ensure_one()

        return 'Licencia aprobada: %s' % self._absence_label()

    def _absence_days(self):
        """Días laborables que cubre la licencia.

        Se descartan domingos y feriados con el mismo criterio que usa el
        registro automático de faltas: si ese día no se trabajaba, no hay
        nada que justificar.
        """
        self.ensure_one()

        if not (self.start_date and self.end_date
                and self.end_date >= self.start_date):
            return []

        Attendance = self.env['hr.attendance'].sudo()
        feriados = Attendance._absence_holidays(self.start_date, self.end_date)

        dias = []
        dia = self.start_date

        while dia <= self.end_date:
            if Attendance._absence_is_working_day(dia, holidays=feriados):
                dias.append(dia)

            dia += timedelta(days=1)

        return dias

    def _remove_absences(self):
        """Deshace lo que había hecho esta licencia en asistencias."""
        if not self.ids:
            return

        ausencias = self.env['hr.attendance'].sudo().search(
            [('license_id', 'in', self.ids)])

        # Las que ya eran una falta antes de la licencia vuelven a serlo: la
        # licencia solo las había justificado. Borrarlas sería perder el
        # registro de un día que la persona efectivamente no vino.
        convertidas = ausencias.filtered('was_unjustified')
        creadas = ausencias - convertidas

        convertidas.write({
            'type_income': 'F',
            'license_id': False,
            'was_unjustified': False,
        })
        creadas.unlink()

    def _generate_absences(self):
        """Rehace las ausencias del período. Es idempotente."""
        Attendance = self.env['hr.attendance'].sudo()
        tz = Attendance._work_tz()

        for record in self:
            record._remove_absences()

            if record.state != 'approved' or not record.employee_id:
                continue

            dias = record._absence_days()

            if not dias:
                continue

            # Las marcas del período, en una sola consulta y agrupadas por
            # día: recorrer día por día contra la base hace cientos de
            # consultas iguales en una licencia larga.
            por_dia = {}

            for marca in Attendance.search([
                    ('employee_id', '=', record.employee_id.id),
                    ('check_in_date', '>=', dias[0]),
                    ('check_in_date', '<=', dias[-1]),
            ]):
                por_dia[marca.check_in_date] = (
                    por_dia.get(marca.check_in_date, Attendance) | marca)

            creadas = justificadas = 0
            nuevas_vals = []

            for dia in dias:
                existentes = por_dia.get(dia)

                if existentes:
                    # Caso típico: el certificado llega días después y el
                    # cron ya había cargado la falta. Se convierte en día
                    # justificado en vez de quedar como ausente sin aviso.
                    #
                    # Solo si TODO el día son faltas: si además hay una
                    # marca real, la persona vino y esa marca manda.
                    faltas = existentes.filtered(
                        lambda a: a.type_income == 'F')

                    if faltas and faltas == existentes:
                        # La justificación original no se pisa: si la
                        # licencia después se cae, el texto de la falta
                        # sigue estando. El motivo de la licencia se lee
                        # por `absence_reason`.
                        faltas.write({
                            'type_income': 'L',
                            'license_id': record.id,
                            'was_unjustified': True,
                        })
                        justificadas += len(faltas)

                    continue

                momento = Attendance._local_to_utc(
                    datetime.combine(dia, time.min), tz)

                nuevas_vals.append({
                    'employee_id': record.employee_id.id,
                    'check_in': momento,
                    'check_out': momento,
                    'type_income': 'L',
                    'license_id': record.id,
                    'justification': record._absence_justification(),
                })

            if nuevas_vals:
                creadas = len(Attendance.create(nuevas_vals))

            _logger.info(
                'Licencia %s (%s), %s al %s: %s ausencias creadas, %s faltas '
                'previas justificadas.',
                record.id, record.employee_id.name, record.start_date,
                record.end_date, creadas, justificadas)

    def action_regenerate_absences(self):
        """Rehace a mano los días justificados de licencias ya aprobadas.

        Es deliberadamente manual: las licencias aprobadas antes de que
        existiera esta generación no se tocan solas al actualizar el
        módulo, porque cargarían días en períodos que ya se liquidaron.
        RRHH decide cuáles vale la pena completar.
        """
        self._check_can_decide()

        licencias = self.filtered(lambda l: l.state == 'approved')

        if not licencias:
            raise UserError(
                'Solo se pueden regenerar los días de una licencia aprobada.')

        licencias._generate_absences()

        # Se cuenta con una consulta y no con `attendance_count`: el One2many
        # quedó en caché desde antes de generar.
        dias = self.env['hr.attendance'].sudo().search_count(
            [('license_id', 'in', licencias.ids)])

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Días justificados',
                'message': '%s licencias regeneradas: %s días en asistencias.'
                           % (len(licencias), dias),
                'type': 'success',
                'sticky': False,
            },
        }

    def action_view_absences(self):
        """Botón inteligente: abre los días justificados por la licencia."""
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': 'Días justificados',
            'res_model': 'hr.attendance',
            'view_mode': 'list,form',
            'domain': [('license_id', '=', self.id)],
            'context': {'create': False},
        }
