# -*- coding: utf-8 -*-
"""Registro de asistencias desde el lector biométrico.

Se invoca por RPC sobre el modelo `hr.enhancement.api`, método
`attendance_webhook`, así que la autenticación la resuelve el login de Odoo.

El circuito está partido en dos por tipo de empleado, para que las reglas de
uno no arrastren al otro:

    attendance_webhook
        ├── _register_eventual_attendance   huella  -> employee_type='eventual'
        └── _register_employee_attendance   rostro  -> employee_type='employee'

Las dos comparten la mecánica de abrir y cerrar la asistencia
(`_process_day_shift` / `_process_night_shift`), pero cada una entra con sus
propios parámetros: mínimo entre entrada y salida, plazo de salida y si puede
dar de alta al empleado. Para cambiar una regla de eventuales sin tocar la de
fijos, alcanza con editar las constantes de su bloque.
"""

import logging

from datetime import datetime, timedelta, time

from odoo import api, models
from odoo.exceptions import ValidationError

_logger = logging.getLogger(__name__)


# Campo del lector -> código del establecimiento donde está ese equipo.
# Es lo que permite guardar en la marca DÓNDE se fichó, que no siempre es
# el establecimiento habitual de la persona.
READER_SITE_CODES = {
    'id_lavalle': 'LV',
    'id_deposito': 'DEP',
}


def _parse_shift_from_dni(dni):
    """Separa el turno del identificador del lector.

    'N12345678' -> ('12345678', 'night')
    '12345678'  -> ('12345678', 'day')
    """
    s = (dni or '').strip()

    if not s:
        return '', 'day'

    if s[0] in ('N', 'n'):
        return s[1:].strip(), 'night'

    return s, 'day'


class HrEnhancementApi(models.AbstractModel):
    _name = 'hr.enhancement.api'
    _description = 'Registro de asistencias desde el lector'

    # Argentina no usa horario de verano, así que el desfase es fijo.
    ARG_UTC_OFFSET = timedelta(hours=3)

    # ==================================================================
    # PARÁMETROS POR TIPO DE EMPLEADO
    # ==================================================================
    # --- EVENTUALES (huella) ---
    EVENTUAL_MIN_MINUTES = 60
    EVENTUAL_DAY_CHECKOUT_LIMIT = time(23, 59, 59)
    EVENTUAL_NIGHT_CHECKOUT_LIMIT = time(9, 0, 0)
    EVENTUAL_AUTOCREATE = True

    # --- FIJOS (rostro) ---
    EMPLOYEE_MIN_MINUTES = 60
    EMPLOYEE_DAY_CHECKOUT_LIMIT = time(23, 59, 59)
    EMPLOYEE_NIGHT_CHECKOUT_LIMIT = time(9, 0, 0)
    EMPLOYEE_AUTOCREATE = True

    # ==================================================================
    # REGLAS PROPIAS DE LAVALLE
    #
    # Valen solo para las marcas que llegan del lector de Lavalle, y solo
    # por esta vía: la carga a mano y la importación siguen igual.
    #
    # 1) La jornada que quedó sin salida se cierra sola con la hora de
    #    salida del horario laboral, en vez de quedar abierta esperando
    #    que RRHH complete la hora.
    # 2) Pasada esta hora, una marca de alguien que todavía no tiene
    #    registro del día se toma como SALIDA y no como entrada: a esa
    #    altura del día nadie está llegando, no fichó al entrar. La
    #    entrada queda vacía para que RRHH cargue la hora real.
    # ==================================================================
    LAVALLE_AUTO_CHECKOUT = True
    LAVALLE_CHECKOUT_FROM = time(16, 0, 0)

    # ==================================================================
    # HELPERS DE ZONA HORARIA
    # ==================================================================
    def _utc_to_ar_local(self, dt_utc):
        """Odoo guarda UTC naive -> hora local argentina naive."""
        return dt_utc - self.ARG_UTC_OFFSET

    def _ar_local_to_utc(self, dt_local):
        """Hora local argentina naive -> UTC naive para guardar."""
        return dt_local + self.ARG_UTC_OFFSET

    def _fmt(self, dt_utc):
        """Formatea en hora local, que es la que entiende quien lee el log."""
        return self._utc_to_ar_local(dt_utc).strftime('%Y-%m-%d %H:%M:%S')

    def _day_checkout_deadline_utc(self, check_in_utc, limit_time):
        """Plazo de salida del turno día: `limit_time` del mismo día local."""
        local_day = self._utc_to_ar_local(check_in_utc).date()

        return self._ar_local_to_utc(datetime.combine(local_day, limit_time))

    def _night_checkout_deadline_utc(self, check_in_utc, limit_time):
        """Plazo de salida del turno noche: `limit_time` del día siguiente."""
        local_day = self._utc_to_ar_local(check_in_utc).date()

        return self._ar_local_to_utc(
            datetime.combine(local_day + timedelta(days=1), limit_time)
        )

    # ==================================================================
    # RESPUESTAS
    # ==================================================================
    def _ok(self, data, message):
        return {'success': True, 'message': message, 'received': data}

    def _error(self, data, message, status_code=400, error_class=None):
        result = {'success': False, 'error': message, 'received': data,
                  'status_code': status_code}

        if error_class:
            result['error_class'] = error_class

        return result

    # ==================================================================
    # PUNTO DE ENTRADA
    # ==================================================================
    @api.model
    def attendance_webhook(self, data):
        _logger.info('Marca recibida del lector: %s', data)

        try:
            parsed = self._parse_webhook_payload(data)

            if parsed['open_method'] == 'FINGERPRINT':
                return self._register_eventual_attendance(parsed, data)

            if parsed['open_method'] == 'FACE_RECOGNITION':
                return self._register_employee_attendance(parsed, data)

            return self._error(
                data, 'openMethod no soportado: %s' % parsed['open_method'])

        except ValueError as error:
            return self._error(data, str(error))
        except ValidationError as error:
            return self._error(data, str(error),
                               error_class=error.__class__.__name__)
        except Exception as error:
            # El rollback evita dejar la transacción a medio camino
            self.env.cr.rollback()
            _logger.exception('Error registrando la marca del lector.')
            return self._error(data, str(error), status_code=500)

    def _parse_webhook_payload(self, data):
        """Valida y normaliza lo que manda el lector."""
        reader_id = (data.get('dni') or '').strip()
        name = (data.get('name') or '').strip()
        check_time = data.get('check_time')

        if not (reader_id and name and check_time):
            raise ValueError("Faltan 'dni', 'name' o 'check_time'.")

        # El lector manda hora local, con o sin milisegundos
        fmt = '%Y-%m-%d %H:%M:%S.%f' if '.' in check_time else '%Y-%m-%d %H:%M:%S'

        try:
            check_local = datetime.strptime(check_time, fmt)
        except (TypeError, ValueError) as error:
            raise ValueError("Formato de 'check_time' inválido: %s" % error)

        dni, type_shift = _parse_shift_from_dni(reader_id)

        return {
            'reader_id': reader_id,
            'dni': dni,
            'name': name,
            'type_shift': type_shift,
            'open_method': data.get('openMethod'),
            'sede': (data.get('sede') or '').strip(),
            'event_type': (data.get('EventType') or '').strip(),
            'check_utc': self._ar_local_to_utc(check_local),
        }

    def _reader_field(self, parsed):
        """De qué lector llegó la marca -> en qué campo del empleado buscar.

        Los dos equipos tienen padrones separados, así que el mismo número
        puede ser de una persona en Lavalle y de otra en Depósito. Por eso
        la marca se resuelve contra UN campo, el del lector que la mandó: si
        se buscara en los dos, un código repetido entre sedes cargaría la
        asistencia en la persona equivocada.

        Lavalle (ZKTeco) manda `sede` y `EventType: ZKTECO`; Depósito
        (Dahua) no manda `sede` y su EventType es el del equipo. Se miran
        las dos señales para no depender de una sola, y la ausencia de ambas
        se toma como Depósito, que es el conector que no manda `sede`.
        """
        if parsed.get('sede', '').lower().startswith('lav'):
            return 'id_lavalle'

        if parsed.get('event_type', '').upper() == 'ZKTECO':
            return 'id_lavalle'

        return 'id_deposito'

    def _reader_label(self, field):
        return 'Lavalle' if field == 'id_lavalle' else 'Depósito'

    def _reader_work_site(self, reader_field):
        """Establecimiento donde está el lector que mandó la marca.

        Es lo que después queda guardado en la asistencia: quien está
        asignado a Depósito pero un día va a Lavalle y ficha ahí, tiene que
        aparecer en el listado de Lavalle, que es donde efectivamente
        trabajó ese día.

        Se busca por código y no por un ID fijo para que siga funcionando
        si las sedes se recrean.
        """
        code = READER_SITE_CODES.get(reader_field)

        if not code:
            return self.env['hr.work.site'].browse()

        site = self.env['hr.work.site'].sudo().search(
            [('code', '=ilike', code)], limit=1)

        if not site:
            # No frena la marca: la asistencia se registra igual y cae al
            # establecimiento habitual del empleado. Pero se avisa, porque
            # sin sede la marca no aparece en los listados por sede y
            # parece no haberse registrado.
            _logger.warning(
                'No hay ninguna sede con el código "%s" (lector %s). La '
                'marca se registra con el establecimiento habitual del '
                'empleado. Cargá el código en Configuración > Ubicaciones '
                'Laborales > Sedes.', code, reader_field)

        return site

    def _is_lavalle(self, reader_field):
        """La marca llegó del lector de Lavalle.

        Se mira el lector que mandó la marca y no el establecimiento de la
        ficha: quien ficha en Lavalle está trabajando en Lavalle ese día,
        aunque en su legajo figure otra sede.
        """
        return reader_field == 'id_lavalle'

    def _is_checkout_only_window(self, reader_field, check_utc):
        """Una marca a esta hora ya no puede ser una entrada.

        Solo aplica en Lavalle y al turno día: el turno noche recién entra
        a las 22:00, así que ahí una marca de la tarde sí puede ser una
        llegada.
        """
        if not (self.LAVALLE_AUTO_CHECKOUT and self._is_lavalle(reader_field)):
            return False

        return (self._utc_to_ar_local(check_utc).time()
                >= self.LAVALLE_CHECKOUT_FROM)

    # ==================================================================
    # RESOLUCIÓN DEL EMPLEADO
    # ==================================================================
    def _resolve_employee(self, parsed, employee_type, autocreate, extra_vals=None):
        """Busca el empleado del lector y, si corresponde, lo da de alta.

        Devuelve (empleado, recien_creado, error).

        La búsqueda incluye inactivos y archivados a propósito: si se los
        ignora, el reingreso de alguien que estuvo de baja intenta crear un
        empleado con un DNI que ya existe y choca contra la restricción de
        unicidad, devolviendo un error 500 en vez de un mensaje claro.

        La búsqueda se hace contra el campo del lector que mandó la marca y
        no contra los dos: los padrones son independientes y un mismo número
        puede ser de otra persona en la otra sede.
        """
        Employee = self.env['hr.employee'].sudo().with_context(active_test=False)

        field = self._reader_field(parsed)
        label = self._reader_label(field)

        def de_baja(employee):
            return (
                'El empleado %s figura dado de baja. RRHH tiene que '
                'reactivarlo antes de que pueda volver a fichar.'
                % employee.name
            )

        employee = Employee.search(
            [(field, '=', parsed['reader_id'])], limit=1)

        if employee:
            if employee.state == 'inactive' or not employee.active:
                return employee, False, de_baja(employee)

            return employee, False, None

        # La persona puede estar cargada pero sin el código de ESTE lector:
        # es lo que pasa la primera vez que alguien de una sede ficha en la
        # otra. Sin este paso se le abriría una ficha nueva y quedaría con
        # la asistencia partida en dos empleados.
        employee = Employee.search([('dni', '=', parsed['dni'])], limit=1) \
            if parsed['dni'] else Employee.browse()

        if employee:
            if employee.state == 'inactive' or not employee.active:
                return employee, False, de_baja(employee)

            employee[field] = parsed['reader_id']

            self._create_temp_attendance_record(
                employee.id,
                parsed['check_utc'],
                'Primera marca en el lector de %s. Se guardó el ID %s en su '
                'ficha, que ya existía por DNI.' % (label, parsed['reader_id']),
            )

            return employee, False, None

        if not autocreate:
            return Employee.browse(), False, (
                'No hay ningún empleado con el identificador %s en el lector '
                'de %s.' % (parsed['reader_id'], label)
            )

        vals = {
            field: parsed['reader_id'],
            'dni': parsed['dni'],
            'name': parsed['name'],
            'employee_type': employee_type,
            'type_shift': parsed['type_shift'],
            'state': 'active',
        }
        vals.update(extra_vals or {})

        return Employee.create(vals), True, None

    # ==================================================================
    # EVENTUALES  (huella)
    # ==================================================================
    def _register_eventual_attendance(self, parsed, data):
        """Registro de eventuales.

        El turno sale del prefijo del identificador: N12345678 es noche,
        12345678 es día. Los eventuales rotan mucho, así que la primera
        marca de un desconocido da de alta al empleado y queda anotada en
        la bitácora para que RRHH complete su ficha.
        """
        employee, created, error = self._resolve_employee(
            parsed,
            employee_type='eventual',
            autocreate=self.EVENTUAL_AUTOCREATE,
        )

        if error:
            if employee:
                self._create_temp_attendance_record(
                    employee.id, parsed['check_utc'], error)

            return self._error(data, error)

        if created:
            self._create_temp_attendance_record(
                employee.id,
                parsed['check_utc'],
                'Primera marcación de empleado eventual. Turno: %s'
                % parsed['type_shift'],
            )

        return self._dispatch_by_shift(
            employee, parsed['check_utc'], data,
            origin='reader_finger',
            min_minutes=self.EVENTUAL_MIN_MINUTES,
            day_limit=self.EVENTUAL_DAY_CHECKOUT_LIMIT,
            night_limit=self.EVENTUAL_NIGHT_CHECKOUT_LIMIT,
            reader_field=self._reader_field(parsed),
        )

    # ==================================================================
    # FIJOS  (rostro)
    # ==================================================================
    def _register_employee_attendance(self, parsed, data):
        """Registro de empleados fijos.

        A diferencia del eventual, el fijo se da de alta con el horario
        laboral por defecto de su tipo, que es el que después usa el cálculo
        de horas y de llegadas tarde. Si tiene que ser otro, RRHH se lo
        cambia en la ficha: puede haber varios horarios cargados.
        """
        schedule = self.env['hr.work.schedule'].sudo()._get_default_for_type(
            'employee')

        employee, created, error = self._resolve_employee(
            parsed,
            employee_type='employee',
            autocreate=self.EMPLOYEE_AUTOCREATE,
            extra_vals={'work_schedule_id': schedule.id},
        )

        if error:
            if employee:
                self._create_temp_attendance_record(
                    employee.id, parsed['check_utc'], error)

            return self._error(data, error)

        if created:
            self._create_temp_attendance_record(
                employee.id,
                parsed['check_utc'],
                'Alta automática de empleado fijo desde el lector facial. '
                'Turno: %s. Falta completar la ficha.' % parsed['type_shift'],
            )

        return self._dispatch_by_shift(
            employee, parsed['check_utc'], data,
            origin='reader_face',
            min_minutes=self.EMPLOYEE_MIN_MINUTES,
            day_limit=self.EMPLOYEE_DAY_CHECKOUT_LIMIT,
            night_limit=self.EMPLOYEE_NIGHT_CHECKOUT_LIMIT,
            reader_field=self._reader_field(parsed),
        )

    # ==================================================================
    # MECÁNICA COMPARTIDA
    # ==================================================================
    def _dispatch_by_shift(self, employee, check_utc, data, origin,
                           min_minutes, day_limit, night_limit,
                           reader_field=None):
        if employee.type_shift == 'night':
            return self._process_night_shift(
                employee, check_utc, data, origin, min_minutes,
                day_limit, night_limit, reader_field)

        if employee.type_shift == 'day':
            return self._process_day_shift(
                employee, check_utc, data, origin, min_minutes,
                day_limit, night_limit, reader_field)

        return self._error(
            data,
            'El empleado %s no tiene un turno válido (%s).'
            % (employee.name, employee.type_shift),
        )

    def _close_expired_attendances(self, employee, check_utc, day_limit,
                                   night_limit, reader_field=None):
        """Cierra las entradas sin salida cuyo plazo ya venció.

        Sin esto una entrada vieja se comía la marca siguiente: la marca se
        usaba para cerrar aquella y la entrada del día no quedaba registrada.
        """
        open_atts = self.env['hr.attendance'].sudo().search([
            ('employee_id', '=', employee.id),
            ('check_out', '=', False),
            ('blocked', '=', False),
        ], order='check_in asc')

        for attendance in open_atts:
            # El turno de la marca y no el actual del empleado: si
            # cambió de día a noche, el plazo de salida de una entrada
            # vieja tiene que seguir siendo el del turno que hacía.
            if attendance.employee_type_shift == 'night':
                deadline = self._night_checkout_deadline_utc(
                    attendance.check_in, night_limit)
            else:
                deadline = self._day_checkout_deadline_utc(
                    attendance.check_in, day_limit)

            if check_utc > deadline:
                self._auto_close_or_flag(
                    employee,
                    attendance,
                    'Se recibió una marca posterior al plazo de salida.',
                    reader_field,
                )

    def _process_day_shift(self, employee, check_utc, data, origin,
                           min_minutes, day_limit, night_limit,
                           reader_field=None):
        Attendance = self.env['hr.attendance'].sudo()
        message = 'marca %s -- ' % self._fmt(check_utc)

        self._close_expired_attendances(
            employee, check_utc, day_limit, night_limit, reader_field)

        local_day = self._utc_to_ar_local(check_utc).date()

        # Se busca por `check_in_date`, que es el día local ya calculado.
        # Un rango sobre `check_in` dejaría afuera la jornada registrada
        # solo con la salida, que tiene la entrada vacía.
        #
        # Las ausencias (faltas, licencias, permisos) se guardan como una
        # asistencia con entrada = salida a la medianoche. No son marcas: si
        # entraran acá, la primera marca real del día se tomaría como la
        # SALIDA de esa ausencia y la entrada no quedaría registrada.
        #
        # `id desc` y no `check_in desc`: con la entrada vacía el orden por
        # `check_in` pone los nulos primero y elegiría la jornada incompleta
        # aunque haya una marca real posterior.
        attendance = Attendance.search([
            ('employee_id', '=', employee.id),
            ('check_in_date', '=', local_day),
            ('blocked', '=', False),
            ('type_income', 'not in', Attendance.ABSENCE_INCOME_TYPES),
        ], limit=1, order='id desc')

        if not attendance:
            # Lavalle, pasada la hora de corte: a esta altura del día nadie
            # está llegando. La marca es la SALIDA de alguien que no fichó
            # al entrar, y la entrada queda vacía a propósito -ponerle una
            # hora inventada le fabricaría horas trabajadas-.
            if self._is_checkout_only_window(reader_field, check_utc):
                site = self._reader_work_site(reader_field)

                new_att = Attendance.create({
                    'employee_id': employee.id,
                    'check_in': False,
                    'check_out': check_utc,
                    'checkout_origin': origin,
                    'create_lector': True,
                    'no_checkin': True,
                    'work_site_id': site.id or False,
                    'justification': (
                        'Entrada sin registrar: la primera marca del día '
                        'llegó %s, pasada la hora de corte de %s. RRHH tiene '
                        'que cargar la hora real de entrada.'
                        % (self._fmt(check_utc),
                           self.LAVALLE_CHECKOUT_FROM.strftime('%H:%M'))
                    ),
                })

                return self._ok(data, message + (
                    'salida sin entrada registrada (%s, %s): la entrada queda '
                    'vacía para que RRHH la complete'
                    % (new_att.id, employee.name)))

            new_att = self.action_create_asistencia(
                hr_attendance=Attendance,
                employee=employee,
                check_utc=check_utc,
                checkin_origin=origin,
                reader_field=reader_field,
            )

            return self._ok(data, message + 'entrada diurna registrada (%s, %s)'
                            % (new_att.id, employee.name))

        if not attendance.check_in:
            # Ya hay una jornada del día registrada desde la salida. Una
            # marca posterior corre esa salida en vez de abrir otra jornada:
            # la entrada sigue siendo la que falta.
            if check_utc > attendance.check_out:
                self._write_checkout(attendance, check_utc, origin)

                return self._ok(data, message + (
                    'salida actualizada (%s, %s); la entrada sigue pendiente '
                    'de carga' % (attendance.id, self._fmt(check_utc))))

            return self._ok(data, message + (
                'marca ignorada, la salida registrada ya es posterior (%s)'
                % self._fmt(attendance.check_out)))

        deadline = self._day_checkout_deadline_utc(attendance.check_in, day_limit)

        # Marca posterior al plazo: no se toma como salida real. Se resuelve
        # como cierre automático, que para el eventual usa la salida pautada
        # y para el fijo deja la salida vacía.
        if check_utc > deadline:
            self._auto_close_or_flag(
                employee, attendance,
                'Marca de salida recibida fuera del plazo permitido (%s).'
                % self._fmt(check_utc),
                reader_field)

            return self._ok(data, message + (
                'marca fuera de plazo: la asistencia %s se resolvió como '
                'cierre automático' % attendance.id))

        checkout_value = check_utc

        if attendance.check_out:
            # Reingreso: se extiende la salida en vez de abrir otra jornada
            if checkout_value <= attendance.check_out:
                return self._ok(data, message + (
                    'marca ignorada, la salida registrada ya es posterior (%s)'
                    % self._fmt(attendance.check_out)))
        else:
            delta_minutes = (
                checkout_value - attendance.check_in).total_seconds() / 60.0

            if delta_minutes < min_minutes:
                reason = (
                    'Intento de salida antes de %d minutos de la entrada (%s).'
                    % (min_minutes, self._fmt(attendance.check_in))
                )
                self._create_temp_attendance_record(
                    employee.id, check_utc, reason)

                return self._error(data, message + reason)

        self._write_checkout(attendance, checkout_value, origin)

        return self._ok(data, message + 'salida diurna registrada (%s, %s)'
                        % (attendance.id, self._fmt(checkout_value)))

    def _process_night_shift(self, employee, check_utc, data, origin,
                             min_minutes, day_limit, night_limit,
                             reader_field=None):
        Attendance = self.env['hr.attendance'].sudo()
        message = 'marca %s -- ' % self._fmt(check_utc)

        self._close_expired_attendances(
            employee, check_utc, day_limit, night_limit, reader_field)

        check_ar = self._utc_to_ar_local(check_utc)

        # Lo que quede abierto después de la limpieza está dentro de plazo
        open_att = Attendance.search([
            ('employee_id', '=', employee.id),
            ('check_out', '=', False),
            ('blocked', '=', False),
        ], limit=1, order='check_in desc')

        if open_att:
            deadline = self._night_checkout_deadline_utc(
                open_att.check_in, night_limit)

            if check_utc > deadline:
                self._auto_close_or_flag(
                    employee, open_att,
                    'Marca de salida nocturna recibida fuera del plazo '
                    'permitido (%s).' % self._fmt(check_utc),
                    reader_field)

                return self._ok(data, message + (
                    'marca fuera de plazo: la asistencia %s se resolvió como '
                    'cierre automático' % open_att.id))

            checkout_value = check_utc

            delta_minutes = (
                checkout_value - open_att.check_in).total_seconds() / 60.0

            if delta_minutes < min_minutes:
                reason = (
                    'Intento de salida antes de %d minutos de la entrada (%s).'
                    % (min_minutes, self._fmt(open_att.check_in))
                )
                self._create_temp_attendance_record(
                    employee.id, check_utc, reason)

                return self._error(data, message + reason)

            self._write_checkout(open_att, checkout_value, origin)

            return self._ok(data, message + 'salida nocturna registrada (%s, %s)'
                            % (open_att.id, self._fmt(checkout_value)))

        # Sin nada abierto: la jornada nocturna arranca el día anterior si la
        # marca llega de madrugada.
        if check_ar.time() <= night_limit:
            entry_day = check_ar.date() - timedelta(days=1)
        else:
            entry_day = check_ar.date()

        night_start = self._ar_local_to_utc(datetime.combine(entry_day, time.min))
        night_end = self._ar_local_to_utc(
            datetime.combine(entry_day, time(23, 59, 59)))

        # Ídem turno día: una falta o una licencia tiene salida cargada,
        # así que sin este filtro la marca nocturna se aplicaría sobre ella.
        attendance = Attendance.search([
            ('employee_id', '=', employee.id),
            ('check_in', '>=', night_start),
            ('check_in', '<=', night_end),
            ('check_out', '!=', False),
            ('blocked', '=', False),
            ('type_income', 'not in', Attendance.ABSENCE_INCOME_TYPES),
        ], limit=1, order='check_in desc')

        if attendance:
            deadline = self._night_checkout_deadline_utc(
                attendance.check_in, night_limit)

            # Ya tiene salida: una marca fuera de plazo no la extiende
            if check_utc > deadline:
                return self._ok(data, message + (
                    'marca fuera de plazo: no se modifica la salida de la '
                    'asistencia %s' % attendance.id))

            checkout_value = check_utc

            if checkout_value <= attendance.check_out:
                return self._ok(data, message + (
                    'marca ignorada, la salida registrada ya es posterior (%s)'
                    % self._fmt(attendance.check_out)))

            self._write_checkout(attendance, checkout_value, origin)

            return self._ok(data, message + 'salida nocturna actualizada (%s, %s)'
                            % (attendance.id, self._fmt(checkout_value)))

        # Madrugada sin nada abierto: es una entrada tarde. Antes se
        # rechazaba y la jornada quedaba sin registrar; la entrada se
        # registra siempre y queda anotada para que RRHH la revise.
        if check_ar.time() <= night_limit:
            self._create_temp_attendance_record(
                employee.id,
                check_utc,
                'Entrada nocturna fuera de horario (%s) sin asistencia previa '
                'para cerrar. Se registró igual como entrada tarde.'
                % self._fmt(check_utc),
            )

        new_att = self.action_create_asistencia(
            hr_attendance=Attendance,
            employee=employee,
            check_utc=check_utc,
            checkin_origin=origin,
            reader_field=reader_field,
        )

        return self._ok(data, message + 'entrada nocturna registrada (%s, %s)'
                        % (new_att.id, employee.name))

    # ==================================================================
    # ESCRITURA
    # ==================================================================
    def _append_justification(self, attendance, reason):
        previous = attendance.justification

        return ('%s | %s' % (previous, reason)) if previous else reason

    def _write_checkout(self, attendance, checkout_utc, origin):
        """Registra la salida real que marcó la persona.

        Las marcas fuera de plazo ya no llegan acá: se resuelven antes con
        `_auto_close_or_flag`, que aplica la regla propia de cada tipo de
        empleado.
        """
        attendance.write({
            'check_out': checkout_utc,
            'checkout_origin': origin,
            'auto_checkout': False,
        })

    def _get_employee_schedule(self, employee):
        """Horario laboral que le aplica al empleado."""
        if employee.employee_type != 'eventual' and employee.work_schedule_id:
            return employee.work_schedule_id

        return self.env['hr.work.schedule'].sudo()._get_default_for_type(
            employee.employee_type)

    def _scheduled_checkout_utc(self, employee, check_in_utc, type_shift=None):
        """Hora de salida pautada para la jornada de esa entrada.

        Sale del horario laboral, no de un número fijo: si mañana cambian
        la hora de salida, el cierre automático la sigue sola.
        """
        schedule = self._get_employee_schedule(employee)

        if not schedule:
            return False

        local_date = self._utc_to_ar_local(check_in_utc).date()

        # `type_shift` llega desde la asistencia que se está cerrando.
        # Sin eso, cerrar una marca vieja de alguien que cambió de
        # turno le calcularía la salida con el horario del turno nuevo.
        if (type_shift or employee.type_shift) == 'night':
            # La salida del turno noche cae al día siguiente
            base_date = local_date + timedelta(days=1)
            hour_end = schedule.hour_end_night
        else:
            base_date = local_date

            if local_date.weekday() == 5:
                hour_end = schedule.saturday_end_hour
            else:
                hour_end = schedule.hour_end

        local_naive = (
            datetime.combine(base_date, time.min)
            + timedelta(hours=float(hour_end or 0.0))
        )

        return self._ar_local_to_utc(local_naive)

    def _auto_close_or_flag(self, employee, attendance, reason,
                            reader_field=None):
        """Resuelve una asistencia que quedó sin salida real.

        - EVENTUAL: se cierra con la hora de salida pautada del horario
          laboral. Antes se cerraba en el tope de marcación (23:59), que
          le inventaba seis horas extras a alguien que se fue a las 17.
        - FIJO DE LAVALLE: también se cierra solo, con esa misma hora
          pautada. Es la regla que pidió la sede: preferir la jornada
          cerrada con el horario de convenio antes que dejarla abierta.
        - FIJO DEL RESTO: la salida queda VACÍA. Se marca "No marcó
          salida" y se bloquea para que RRHH cargue la hora real; el
          sistema no le inventa un horario a un mensualizado.
        """
        if not attendance.check_in:
            # Jornada registrada solo con la salida: no hay entrada que
            # cerrar y no hay con qué calcular la hora pautada.
            return False

        if employee.employee_type == 'eventual' or self._is_lavalle(reader_field):
            checkout = self._scheduled_checkout_utc(
                employee, attendance.check_in, attendance.employee_type_shift)

            if not checkout or checkout < attendance.check_in:
                checkout = attendance.check_in

            self._auto_close_attendance(
                attendance, checkout,
                '%s Cierre automático por falta de fichar la salida: se tomó '
                'la hora de salida del horario laboral (%s).'
                % (reason, self._fmt(checkout)))

            return True

        attendance.write({
            'no_checkout': True,
            'blocked': True,
            'justification': self._append_justification(
                attendance,
                '%s La salida queda sin completar para que RRHH cargue la '
                'hora real.' % reason),
        })

        return False

    def _auto_close_attendance(self, attendance, checkout_utc, reason):
        """Cierra una asistencia abierta en el límite permitido."""
        if checkout_utc < attendance.check_in:
            checkout_utc = attendance.check_in

        attendance.write({
            'check_out': checkout_utc,
            'checkout_origin': 'auto',
            'auto_checkout': True,
            'blocked': True,
            'no_checkout': True,
            'justification': self._append_justification(attendance, reason),
        })

    def action_create_asistencia(self, hr_attendance, employee, check_utc,
                                 checkin_origin, type_income=False,
                                 reader_field=None):
        vals = {
            'employee_id': employee.id,
            'check_in': check_utc,
            'create_lector': True,
            'checkin_origin': checkin_origin,
        }

        # El establecimiento del LECTOR, no el de la ficha: es dónde estuvo
        # la persona ese día. Si no se puede resolver, `create` cae en el
        # habitual del empleado.
        site = self._reader_work_site(reader_field)

        if site:
            vals['work_site_id'] = site.id

        # 'P' es el valor por defecto: se omite a propósito para que el
        # cálculo de retraso marque solo "Presente Tarde" cuando la marca
        # llega fuera de la tolerancia del horario laboral.
        if type_income and type_income != 'P':
            vals['type_income'] = type_income

        return hr_attendance.create(vals)

    def _create_temp_attendance_record(self, employee_id, check_date, notes):
        """Bitácora de marcas que no se pudieron aplicar."""
        self.env['hr.temp.attendance'].sudo().create({
            'employee_id': employee_id,
            'check_date': check_date,
            'notes': notes,
        })
