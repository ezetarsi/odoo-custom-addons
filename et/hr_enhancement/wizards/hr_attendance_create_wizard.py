from odoo import models, fields, api, _
from odoo.exceptions import ValidationError
from odoo.tools import float_round
from datetime import date
import base64
import io
import xlsxwriter
from . import excel

class HrAttendanceCreateWizard(models.TransientModel):
    _name = 'hr.attendance.create.wizard'
    _description = 'Asistente para crear registros de asistencia'

    # El dominio va en el campo y no solo en la vista: la baja NO archiva al
    # empleado -deja `active` en True y solo le cambia el estado-, así que
    # sin esto el desplegable seguía ofreciendo a los dados de baja y era
    # fácil cargarle una asistencia a alguien que ya no trabaja.
    employee_id = fields.Many2one(
        'hr.employee', string='Empleado', required=True,
        domain="[('state', '!=', 'inactive')]")
    check_date_hour = fields.Datetime(string='Ingreso/Salida', default=fields.Datetime.now, required=True)

    # La justificación NO va como required a nivel de campo: si lo fuera,
    # sería obligatoria para todos y no habría forma de eximir a nadie. Se
    # exige desde `justification_required`, que mira quién está cargando.
    justificacion = fields.Text(string='Justificación')

    justification_required = fields.Boolean(
        string='Justificación obligatoria',
        compute='_compute_justification_required',
        help='Falso solo para Administrador RR.HH.: es quien carga a mano '
             'todos los días y explicar cada marca sería puro trámite.')

    @api.depends_context('uid')
    def _compute_justification_required(self):
        """Quién tiene que justificar la carga a mano.

        El Administrador de RR.HH. no: cargar asistencias es parte de su
        trabajo diario. El Supervisor sí, porque para él es la excepción y
        conviene que quede escrito por qué la hizo.

        Se mira Administrador y no Supervisor porque el primero implica al
        segundo: preguntar por Supervisor daría verdadero también para el
        administrador y no distinguiría a nadie.
        """
        obligatoria = not self.env.user.has_group(
            'hr_enhancement.group_hr_administrador')

        for wizard in self:
            wizard.justification_required = obligatoria


    def _set_justification_vals(self, vals, current_attendance=None):
        """
            Coloca la justificación en el único campo 'justification'.
            Si ya existe texto previo (en vals o en el registro actual), concatena con ' / '.
        """
        j = (self.justificacion or '').strip()
        if not j:
            return vals
        if 'justification' not in self.env['hr.attendance']._fields:
            return vals
        existing = ''
        if current_attendance:
            existing = (current_attendance.justification or '').strip()
        else:
            existing = (vals.get('justification') or '').strip()
        vals['justification'] = f"{existing} / {j}" if existing else j
        return vals 

    def action_confirm(self):
        self.ensure_one()
        #validar si esta en el grupo de RRHH
        is_allowed = (
            self.env.user.has_group('hr_enhancement.group_hr_administrador') or
            self.env.user.has_group('hr_enhancement.group_hr_supervisor')
        )
        if not is_allowed:
            # Podrías usar ValidationError, pero semánticamente AccessError calza mejor
            raise ValidationError(_("No tienes permisos para realizar esta acción."))

        # El `required` de la vista lo puede saltear cualquiera que llame al
        # método por otro camino, así que la exigencia se repite acá: es la
        # única que corre siempre.
        if self.justification_required and not (self.justificacion or '').strip():
            raise ValidationError(_(
                "Escribí la justificación: es obligatoria para cargar una "
                "asistencia a mano."))

        emp = self.employee_id
        dt = self.check_date_hour
        attendance = self.env['hr.attendance']

        # Solo se busca una entrada abierta DEL MISMO DÍA.
        #
        # Antes se tomaba la última abierta sin mirar la fecha, y como en los
        # fijos el lector deja la salida vacía a propósito, las abiertas se
        # acumulan. Resultado: al registrar una asistencia de hoy, el
        # asistente le ponía la salida de hoy a una entrada de hace tres
        # días -inventando 70 horas trabajadas- o chocaba contra la
        # validación de solapamiento y no dejaba cargar nada.
        #
        # Con la fecha acotada, una entrada vieja sin salida se queda como
        # está -aparece en "Sin marcar salida" para que RRHH la corrija- y
        # la marca de hoy se puede cargar igual.
        dia_local = attendance._to_local(dt, attendance._work_tz()).date()

        open_att = attendance.search([
            ('employee_id', '=', emp.id),
            ('check_out', '=', False),
            ('check_in_date', '=', dia_local),
        ], order='check_in desc', limit=1)

        if open_att:
            # Cerrar la abierta con la fecha/hora elegida
            if dt < open_att.check_in:
                raise ValidationError(_("La hora de salida (%s) no puede ser anterior a la hora de entrada abierta (%s).")
                                       % (fields.Datetime.to_string(dt), fields.Datetime.to_string(open_att.check_in)))
            write_vals = {'check_out': dt}
            write_vals = self._set_justification_vals(write_vals, current_attendance=open_att)
            open_att.write(write_vals)
            rec = open_att
        else:
            # 2) ¿Ya existe una asistencia cerrada que cubra ese instante?
            overlap = attendance.search([
                ('employee_id', '=', emp.id),
                ('check_in', '<=', dt),
                ('check_out', '>=', dt),
            ], limit=1)
            if overlap:
                raise ValidationError(_("Ya existe una asistencia registrada que cubre ese horario:\n"
                                        "Entrada: %s  -  Salida: %s")
                                      % (fields.Datetime.to_string(overlap.check_in),
                                         fields.Datetime.to_string(overlap.check_out)))
            # 3) No hay abierta del día -> crear ENTRADA nueva
            #
            # `employee_type` y `employee_type_shift` no se mandan: son
            # campos related almacenados sobre el empleado, así que
            # escribirlos no llena la asistencia, escribe en la FICHA del
            # empleado. Se completan solos al crear.
            create_vals = self._set_justification_vals({
                'employee_id': emp.id,
                'check_in': dt,
            })
            rec = attendance.create(create_vals)

        return {
            'type': 'ir.actions.act_window',
            'res_model': 'hr.attendance',
            'res_id': rec.id,
            'view_mode': 'tree,form',
            'name': _('Asistencia asignada'),
            'target': 'current',
        }