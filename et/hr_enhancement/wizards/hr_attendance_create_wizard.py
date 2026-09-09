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

    # Hasta ahora el establecimiento se resolvía solo, adentro de
    # hr.attendance.create(), y quien cargaba no tenía forma de saber cuál
    # le iba a tocar ni de corregirlo. Se muestra acá, ya propuesto, para
    # que se vea antes de confirmar.
    work_site_id = fields.Many2one(
        'hr.work.site', string='Establecimiento',
        help='Dónde se registra la marca. Se propone uno y se puede '
             'cambiar: sirve para el que un día trabajó en otra sede.\n\n'
             'Lo que quede acá es lo que se guarda, se cree una entrada '
             'nueva o se cierre una que ya estaba abierta.')

    # Lo último que propuso el onchange. Es lo que permite distinguir "este
    # valor lo puso el asistente" de "este valor lo eligió una persona":
    # sin eso, cualquier cambio de fecha volvía a proponer y pisaba la sede
    # elegida a mano, sin avisar.
    work_site_proposed_id = fields.Many2one(
        'hr.work.site', string='Establecimiento propuesto')

    def _open_attendance(self):
        """La entrada abierta del mismo día, si la hay.

        Es la que el asistente va a cerrar en vez de crear una nueva. La
        buscan dos: el onchange -para proponer el establecimiento con el
        que se registró- y action_confirm -para cerrarla-. Va en un método
        porque si cada uno usara su propio criterio, el asistente
        propondría una cosa y guardaría otra.

        Se acota AL MISMO DÍA. Antes se tomaba la última abierta sin mirar
        la fecha, y como en los fijos el lector deja la salida vacía a
        propósito, las abiertas se acumulan. Resultado: al registrar una
        asistencia de hoy, el asistente le ponía la salida de hoy a una
        entrada de hace tres días -inventando 70 horas trabajadas- o
        chocaba contra la validación de solapamiento y no dejaba cargar
        nada.

        Con la fecha acotada, una entrada vieja sin salida se queda como
        está -aparece en "Sin marcar salida" para que RRHH la corrija- y
        la marca de hoy se puede cargar igual.
        """
        self.ensure_one()

        attendance = self.env['hr.attendance']

        if not self.employee_id or not self.check_date_hour:
            return attendance

        dia_local = attendance._to_local(
            self.check_date_hour, attendance._work_tz()).date()

        return attendance.search([
            ('employee_id', '=', self.employee_id.id),
            ('check_out', '=', False),
            ('check_in_date', '=', dia_local),
        ], order='check_in desc', limit=1)

    @api.onchange('employee_id', 'check_date_hour')
    def _onchange_work_site(self):
        """Propone el establecimiento que le va a quedar a la marca.

        Si hay una entrada abierta de ese día, el asistente la va a cerrar
        y se propone el establecimiento con el que se registró: casi
        siempre lo puso el lector, que sabe dónde fichó la persona de
        verdad, mejor que el habitual de la ficha. Proponer otro y
        guardarlo sería pisar el único dato bueno que hay.

        Si no hay ninguna, se va a crear una entrada nueva y se propone el
        habitual del empleado, que es el mismo criterio que aplica
        hr.attendance.create() cuando el campo llega vacío.

        Es una PROPUESTA, no una imposición: si quien carga ya eligió una
        sede a mano, se respeta. Por eso se compara contra la propuesta
        anterior y no contra vacío. Sin esa comparación, tocar la hora
        después de elegir el establecimiento lo devolvía al habitual del
        empleado y la marca terminaba guardada en la sede equivocada.
        """
        if not self.employee_id:
            self.work_site_id = False
            self.work_site_proposed_id = False
            return

        habitual = self.employee_id._get_main_work_site()
        abierta = self._open_attendance()

        propuesta = (
            (abierta.work_site_id or habitual) if abierta else habitual)

        # Solo se pisa lo que había puesto el propio asistente.
        if not self.work_site_id or self.work_site_id == self.work_site_proposed_id:
            self.work_site_id = propuesta

        self.work_site_proposed_id = propuesta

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

        # El mismo criterio que usó el onchange para proponer el
        # establecimiento: se busca sobre `_open_attendance` y no acá para
        # que no puedan discrepar.
        open_att = self._open_attendance()

        if open_att:
            # Cerrar la abierta con la fecha/hora elegida
            if dt < open_att.check_in:
                raise ValidationError(_("La hora de salida (%s) no puede ser anterior a la hora de entrada abierta (%s).")
                                       % (fields.Datetime.to_string(dt), fields.Datetime.to_string(open_att.check_in)))
            write_vals = {'check_out': dt}

            # El establecimiento se guarda tal como quedó en el asistente,
            # que es lo que quien carga tuvo a la vista. Solo cuando está
            # vacío se deja el que ya tenía la marca: borrarlo no es una
            # decisión que el formulario permita expresar.
            if self.work_site_id:
                write_vals['work_site_id'] = self.work_site_id.id

            write_vals = self._set_justification_vals(write_vals, current_attendance=open_att)
            open_att.write(write_vals)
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
            # El establecimiento va explícito: si se manda vacío, create()
            # cae igual al habitual del empleado, pero mandarlo es lo que
            # respeta el que se haya elegido a mano en el asistente.
            create_vals = self._set_justification_vals({
                'employee_id': emp.id,
                'check_in': dt,
                'work_site_id': self.work_site_id.id or False,
            })
            attendance.create(create_vals)

        # Solo cerrar el modal: quien carga se queda donde estaba.
        #
        # Antes se devolvía una acción que abría la lista completa de
        # asistencias. Eso sacaba al usuario de la pantalla en la que venía
        # trabajando -su establecimiento, sus filtros, su página- para
        # dejarlo en un listado de 16.000 registros, y para seguir cargando
        # había que volver a armar todo.
        #
        # La lista de abajo se refresca sola: el botón Crear abre este
        # asistente con un on_close que la recarga
        # (static/src/js/attendance_list_button.js).
        return {'type': 'ir.actions.act_window_close'}