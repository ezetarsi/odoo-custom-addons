from odoo import models, fields, api, _
from odoo.exceptions import ValidationError, UserError
from datetime import timedelta

class hrLicense(models.Model):
    _name = 'hr.license'
    _inherit = ['mail.thread', 'mail.activity.mixin'] 
    _description = 'Licencia del Empleado'

    description = fields.Text('Descripción', tracking=True)
    employee_id = fields.Many2one('hr.employee', string="Empleado", tracking=True)
    employee_name = fields.Char(string="Nombre del Empleado", store=True, readonly=True)
    work_area_id = fields.Many2one('hr.work.area', string='Área de trabajo', ondelete='set null', tracking=True)
    work_site_id = fields.Many2one('hr.work.site', string='Establecimiento', ondelete='set null', tracking=True)
    requested_date = fields.Datetime('Fecha solicitada', default=lambda self: fields.Datetime.now())
    start_date = fields.Date('Fecha Inicio', required=True, default=fields.Date.today, tracking=True)
    end_date = fields.Date('Fecha Fin', store=True, default=fields.Date.today, tracking=True)
    days_qty = fields.Integer('Cantidad de días', default=0, compute='_compute_days_qty', required=True, readonly=True, tracking=True, store=True)
    license_type_id = fields.Many2one('hr.license.type', string='Tipo de Licencia', domain="[('active', '=', True)]", required=True, tracking=True)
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
        res = super().default_get(fields)
        # Buscar el empleado del usuario actual
        employee = self.env['hr.employee'].search([('user_id', '=', self.env.uid)], limit=1)
        if employee:
            res['employee_id'] = employee.id
            res['employee_name'] = employee.name or ''
            res['work_area_id'] = employee.work_area_id.id or False
            res['work_site_id'] = employee._get_main_work_site().id or False
        return res
    
    @api.constrains('employee_id', 'employee_name')
    def _check_employee_identification(self):
        for record in self:
            if not record.employee_id and not (record.employee_name or '').strip():
                raise ValidationError(
                    'Debe seleccionar un empleado o ingresar su nombre.'
                )
        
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

        partners = groups.mapped('users').mapped('partner_id')

        if not partners:
            fallback_group = (
                self.env.ref(
                    'hr_enhancement.group_hr_administrador',
                    raise_if_not_found=False,
                )
                or self.env.ref('hr.group_hr_manager', raise_if_not_found=False)
            )

            if fallback_group:
                partners = fallback_group.users.mapped('partner_id')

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
            record.state = 'pending'
            
            # Notificar a RRHH
            subject = _("Nueva solicitud de licencia")
            body = _(
                "<p>El empleado <b>%s</b> solicitó una licencia:</p>"
                "<ul>"
                "<li><b>Tipo:</b> %s</li>"
                "<li><b>Establecimiento:</b> %s</li>"
                "<li><b>Área:</b> %s</li>"
                "<li><b>Período:</b> %s al %s (%s días)</li>"
                "<li><b>Motivo:</b> %s</li>"
                "</ul>"
            ) % (
                record.employee_id.name or record.employee_name or '',
                record.license_type_id.name or '',
                record.work_site_id.name or 'Sin especificar',
                record.work_area_id.name or 'Sin especificar',
                record.start_date or '',
                record.end_date or '',
                record.days_qty or 0,
                (record.reason or '').replace('\n', '<br/>'),
            )
            record._notify_license_managers(subject, body)

    def action_approve(self):
        for record in self:
            if record.state != 'pending':
                raise ValidationError('Solo se puede aprobar una licencia en estado Pendiente.')
            record.state = 'approved'
            record.approver_id = self.env.user.id
            record.approver_date = fields.Datetime.now()
            
            # Notificar al empleado
            subject = _("Solicitud de licencia aprobada")
            body = _(
                "<p>Tu solicitud de licencia fue <b>aprobada</b>.</p>"
                "<ul>"
                "<li><b>Tipo:</b> %s</li>"
                "<li><b>Período:</b> %s al %s (%s días)</li>"
                "</ul>"
            ) % (
                record.license_type_id.name or '',
                record.start_date or '',
                record.end_date or '',
                record.days_qty or 0,
            )
            record._notify_employee(subject, body)

    def action_reject(self):
        for record in self:
            if record.state != 'pending':
                raise UserError('Solo se puede rechazar una licencia en estado Pendiente.')
            record.state = 'rejected'
            record.reject_id = self.env.user.id
            record.reject_date = fields.Datetime.now()
            
            # Notificar al empleado
            subject = _("Solicitud de licencia rechazada")
            body = _(
                "<p>Tu solicitud de licencia fue <b>rechazada</b>.</p>"
                "<ul>"
                "<li><b>Tipo:</b> %s</li>"
                "<li><b>Período:</b> %s al %s (%s días)</li>"
                "</ul>"
            ) % (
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

        return super().create(vals_list)
                