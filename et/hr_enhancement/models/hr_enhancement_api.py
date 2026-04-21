from odoo import http, api, SUPERUSER_ID, models, re
from odoo.http import request
from odoo.exceptions import ValidationError
from datetime import datetime, timedelta, time
import pytz, math, odoo, logging
_logger = logging.getLogger(__name__)


def _float_to_time(f):
    """Convierte 7.5 -> 07:30, 17.0 -> 17:00 (float a time)."""
    if f is None:
        return time(0, 0, 0)
    h = int(math.floor(f))
    m = int(round((f - h) * 60))
    if m == 60:  # por si entra 7.99999
        h += 1
        m = 0
    h = max(0, min(23, h))
    m = max(0, min(59, m))
    return time(h, m, 0)

def _parse_shift_from_dni(dni: str):
    s = (dni or '').strip()
    if not s:
        return '', 'day'
    if s[0] in ('N', 'n'):
        core = s[1:].strip()
        return core, 'night'
    return s, 'day'

class HrEnhancementApi(models.AbstractModel):
    _name = 'hr.enhancement.api'
    _description = 'API hr_enhancement sin http.route'


    @api.model
    def attendance_webhook(self, data):
        # Para ver lo que llega siempre
        _logger.info("Received attendance webhook data: %s", data)
        reg = odoo.registry('one')
        env = self.env
        with reg.cursor() as cr:
            try:
                employee_dni = data.get('dni')
                employee_name = data.get('name')
                check_time = data.get('check_time')
                open_method = data.get('openMethod')

                if not (employee_dni and employee_name and check_time):
                    return {'success': False, 'error': "Faltan 'dni', 'name' o 'check_time'.", 'received': data}

                # Soporta con o sin milisegundos
                fmt = "%Y-%m-%d %H:%M:%S.%f" if '.' in check_time else "%Y-%m-%d %H:%M:%S"
                try:
                    check_local = datetime.strptime(check_time, fmt)   # datetime naive
                except Exception as pe:
                    return {'success': False, 'error': f"Formato de 'check_time' inválido: {pe}", 'received': data}

                check_utc = check_local + timedelta(hours=3)  # Convertir a UTC
                # Paramétricas (seguras) EVENTUAL
                hr_enhancement = env['ir.config_parameter'].sudo()
                p_day_start_limit   = _float_to_time(float(hr_enhancement.get_param('hr_enhancement.hour_start_day_check')) + 3)
                p_day_end_limit     = _float_to_time(float(hr_enhancement.get_param('hr_enhancement.hour_end_day_check')) + 3)
                p_night_start_limit = _float_to_time(float(hr_enhancement.get_param('hr_enhancement.hour_start_night_check')) + 3)
                p_night_end_limit   = _float_to_time(float(hr_enhancement.get_param('hr_enhancement.hour_end_night_check')) + 3)
                #EMPLEADO
                p_day_start_limit_inicio_marcado = _float_to_time(float(hr_enhancement.get_param('hr_enhancement.hour_start_day_check_employee')) + 3)

                day = check_utc.date()
                start_limit_day = datetime.combine(day, p_day_start_limit)
                end_limit_day   = datetime.combine(day, p_day_end_limit)
                start_limit_night = datetime.combine(day, p_night_start_limit)
                end_limit_night   = datetime.combine(day, p_night_end_limit)
                start_limit_day_inicio_marcado_employee = datetime.combine(day, p_day_start_limit_inicio_marcado)
                hr_attendance = env['hr.attendance'].sudo()
                hr_employee = env['hr.employee'].sudo()
                employee = hr_employee.search([('id_lector', '=', employee_dni), ('state', '!=', 'inactive')], limit=1)
                message = f'ingreso: {check_utc.strftime("%Y-%m-%d %H:%M:%S")}--'
                dni, type_shift = _parse_shift_from_dni(employee_dni)
                day_start= datetime.combine(check_utc.date(), time.min)
                day_end = datetime.combine(check_utc.date(), time.max)
                content = {'success': True, 'message': message, 'received': data}
                type_income = 'P'  # Por defecto, marcado normal
                if open_method == 'FACE_RECOGNITION':
                    if not employee:
                        employee = hr_employee.create({
                            'id_lector': employee_dni,
                            'dni': employee_dni,
                            'name': employee_name,
                            'employee_type': 'employee',
                            'state': 'active',
                            'work_schedule_id': env['hr.work.schedule'].search([('type', '=', 'employee'), ('state', '=', 'active')], limit=1).id,
                        })
                        if check_utc > start_limit_day_inicio_marcado_employee:
                            type_income = 'PT'
                            self._create_temp_attendance_record(employee.id, check_utc, 'Crear Empleado asignado (%s-%s)' % (start_limit_day.strftime("%H:%M"), end_limit_day.strftime("%H:%M")))
                            self.action_create_asistencia(hr_attendance, employee, check_utc, checkin_origin='reader_face', type_income=type_income)
                            message += '--asistencia fuera del rango diurno de inicio de marcado, pero se registró como PT'
                        else:
                            open_att = self.action_create_asistencia(hr_attendance, employee, check_utc, checkin_origin='reader_face')
                            message += f'--asistencia abierta: {open_att.id}, {employee.name}'
                    else:
                        day_start= datetime.combine(check_utc.date(), time.min)
                        day_end = datetime.combine(check_utc.date(), time.max)
                        # Limites del día (para agrupar por día local)
                        open_att = hr_attendance.search([
                            ('employee_id', '=', employee.id),
                            ('check_in', '>=', day_start),
                            ('check_in', '<=', day_end)], limit=1, order='check_in desc')
                        if open_att:
                            #que no marque salida antes de 60 minutos de la entrada
                            min_minutes = 60
                            delta_minutes = (check_utc - open_att.check_in).total_seconds() / 60.0
                            if delta_minutes < min_minutes:
                                self._create_temp_attendance_record(employee.id, check_utc, 'Intento marcar la salida antes de %d minutos de la entrada (%s)' % (min_minutes, open_att.check_in.strftime("%Y-%m-%d %H:%M")))    
                                message += f'--la salida debe ser al menos {min_minutes} minutos después de la entrada ({open_att.check_in.strftime("%Y-%m-%d %H:%M")})'
                                return {'success': False, 'error': message, 'received': data}
                            open_att.write({
                                'check_out': check_utc,
                                'checkout_origin': 'reader_face',
                                'auto_checkout': True,
                                'blocked': True,
                            })
                            message += f' (asistencia cerrada: {open_att.id})'
                        else:
                            if check_utc > start_limit_day_inicio_marcado_employee:
                                self._create_temp_attendance_record(employee.id, check_utc, 'Intento marcar Entrada fuera del rango diurno (%s-%s)' % (start_limit_day.strftime("%H:%M"), end_limit_day.strftime("%H:%M")))
                                self.action_create_asistencia(hr_attendance, employee, check_utc, checkin_origin='reader_face', type_income='PT')
                                message += '--asistencia fuera del rango diurno de inicio de marcado, pero se registró como PT'
                            else:
                                open_att = self.action_create_asistencia(hr_attendance, employee, check_utc, checkin_origin='reader_face')
                                message += f'--asistencia abierta: {open_att.id}, {employee.name}'
                elif open_method == 'FINGERPRINT':
                    if not employee:
                        employee = hr_employee.create({
                            'id_lector': employee_dni,
                            'dni': dni,
                            'name': employee_name,
                            'employee_type': 'eventual',
                            'type_shift': type_shift,
                            'state': 'active',
                        })
                        # lo registro en el hr temp attendance
                        self._create_temp_attendance_record(employee.id, check_utc, 'Primera asistencia de creacion (%s-%s)' % (start_limit_day.strftime("%H:%M"), end_limit_day.strftime("%H:%M")))
                        content = {'success': True, 'message': f'Empleado creado: {employee.name} ({employee.id})', 'received': data}
                    else:
                        self._block_previous_open_attendances(
                            employee=employee,
                            check_utc=check_utc,
                            end_limit_day_time=time(20, 0),
                            end_limit_night_time=time(9, 0),
                            reason='Bloqueo automático por nueva entrada diurna; quedó una asistencia anterior abierta.'
                        )

                        if employee.type_shift == 'day':
                            content = self._process_day_shift_attendance(employee, check_utc, data, type_income, start_limit_day)
                        elif employee.type_shift == 'night':
                            content = self._process_night_shift_attendance(employee, check_utc, data, type_income, start_limit_night, end_limit_night)

                return content
            except ValidationError as ve:
                return {'success': False, 'error': str(ve), 'error_class': ve.__class__.__name__, 'received': data, 'status_code': 400}
            except Exception as e:
                # rollback explícito por si quedó algo a medio camino
                env.cr.rollback()
                return {'success': False, 'error': str(e), 'received': data, 'status_code': 500}

    def _process_day_shift_attendance(self, employee, check_utc, data, type_income, start_limit_day):
        hr_attendance = self.env['hr.attendance'].sudo()
        day_start = datetime.combine(check_utc.date(), time.min)
        day_end = datetime.combine(check_utc.date(), time.max)
        dow = check_utc.weekday()
        success = True
        open_att = hr_attendance.search([
            ('employee_id', '=', employee.id),
            ('check_in', '>=', day_start),
            ('check_in', '<=', day_end),
            ('blocked', '=', False),
        ], limit=1, order='check_in desc')
        message = f'ingreso: {check_utc.strftime("%Y-%m-%d %H:%M:%S")}--'

        if open_att:
            min_minutes = 60
            delta_minutes = (check_utc - open_att.check_in).total_seconds() / 60.0
            if delta_minutes < min_minutes:
                self._create_temp_attendance_record(employee.id, check_utc, 'Intento marcar la salida antes de %d minutos de la entrada (%s)' % (min_minutes, open_att.check_in.strftime("%Y-%m-%d %H:%M")))    
                message += f'--la salida debe ser al menos {min_minutes} minutos después de la entrada ({open_att.check_in.strftime("%Y-%m-%d %H:%M")})'
                return {'success': False, 'error': message, 'received': data}
            open_att.write({'check_out': check_utc, 'checkout_origin': 'reader_finger', 'auto_checkout': True})
            message = f' (asistencia cerrada: {open_att.id})'
        else:
            if dow in [0,1,2,3,4]:  # Lunes a Viernes
                if check_utc > start_limit_day:
                    self._create_temp_attendance_record(employee.id, check_utc, 'Intento marcar la entrada fuera del rango diurno (%s)' % (start_limit_day.strftime("%H:%M")))
                    type_income = 'PT'
            elif dow == 5:  # Sábado
                start_limit_day = start_limit_day + timedelta(hours=1)
                if check_utc > start_limit_day:
                    self._create_temp_attendance_record(employee.id, check_utc, 'Intento marcar la entrada fuera del rango diurno (%s)' % (start_limit_day.strftime("%H:%M")))
                    type_income = 'PT'
            open_att = self.action_create_asistencia(hr_attendance, employee, check_utc, checkin_origin='reader_finger', type_income=type_income)
            message += f' (asistencia abierta: {open_att.id}, {open_att.employee_id.name})'
            
        return {'success': success, 'message': message, 'received': data}
    
    def _process_night_shift_attendance(self, employee, check_utc, data, type_income, start_limit_night, end_limit_night):
        hr_attendance = self.env['hr.attendance'].sudo()
        message = f'ingreso: {check_utc.strftime("%Y-%m-%d %H:%M:%S")}--'

        # 1) Buscar asistencia abierta
        open_att = hr_attendance.search([
            ('employee_id', '=', employee.id),
            ('check_out', '=', False),
            ('blocked', '=', False),
        ], limit=1, order='check_in desc')

        if open_att:
            min_minutes = 60
            delta_minutes = (check_utc - open_att.check_in).total_seconds() / 60.0

            if delta_minutes < min_minutes:
                self._create_temp_attendance_record(
                    employee.id,
                    check_utc,
                    'Intento marcar la salida antes de %d minutos de la entrada (%s)' % (
                        min_minutes,
                        open_att.check_in.strftime("%Y-%m-%d %H:%M")
                    )
                )
                message += f'la salida debe ser al menos {min_minutes} minutos después de la entrada ({open_att.check_in.strftime("%Y-%m-%d %H:%M")})'
                return {'success': False, 'error': message, 'received': data}

            checkout_deadline = datetime.combine(
                open_att.check_in.date() + timedelta(days=1),
                end_limit_night.time()
            )

            if check_utc > checkout_deadline:
                self._create_temp_attendance_record(
                    employee.id,
                    check_utc,
                    'Intento marcar la salida fuera del rango nocturno (%s)' % checkout_deadline.strftime("%Y-%m-%d %H:%M")
                )
                message += f'salida nocturna fuera de rango. Límite: {checkout_deadline.strftime("%Y-%m-%d %H:%M")}'
                return {'success': False, 'error': message, 'received': data}

            open_att.write({
                'check_out': check_utc,
                'checkout_origin': 'reader_finger',
            })
            message += f'asistencia nocturna cerrada: {open_att.id}, {employee.name}'
            return {'success': True, 'message': message, 'received': data}

        # 2) Si no hay abierta, buscar la última cerrada de la jornada nocturna
        last_att = hr_attendance.search([
            ('employee_id', '=', employee.id),
            ('check_out', '!=', False),
            ('blocked', '=', False),
        ], limit=1, order='check_in desc')

        if last_att:
            checkout_deadline = datetime.combine(
                last_att.check_in.date() + timedelta(days=1),
                end_limit_night.time()
            )

            same_night_shift = (
                check_utc.date() == (last_att.check_in.date() + timedelta(days=1))
            )

            if same_night_shift and check_utc <= checkout_deadline:
                if check_utc > last_att.check_out:
                    last_att.write({
                        'check_out': check_utc,
                        'checkout_origin': 'reader_finger',
                    })
                    message += f'asistencia nocturna actualizada: {last_att.id}, salida={check_utc.strftime("%Y-%m-%d %H:%M:%S")}'
                    return {'success': True, 'message': message, 'received': data}
                else:
                    message += f'la nueva salida no es mayor a la ya registrada ({last_att.check_out.strftime("%Y-%m-%d %H:%M:%S")})'
                    return {'success': False, 'error': message, 'received': data}

        # 3) Si no hay abierta ni una cerrada actualizable, recién ahí crear nueva entrada nocturna
        entry_deadline = start_limit_night

        # Evitar abrir una nueva nocturna de madrugada/mañana por error
        if check_utc.time() < start_limit_night.time():
            self._create_temp_attendance_record(
                employee.id,
                check_utc,
                'No existe asistencia nocturna abierta para cerrar y la marca no corresponde a una entrada nocturna'
            )
            message += 'no existe asistencia nocturna abierta para cerrar'
            return {'success': False, 'error': message, 'received': data}

        if check_utc > entry_deadline:
            type_income = 'PT'
            self._create_temp_attendance_record(
                employee.id,
                check_utc,
                'Intento marcar la entrada nocturna fuera del rango (%s)' % entry_deadline.strftime("%H:%M")
            )

        new_att = self.action_create_asistencia(
            hr_attendance=hr_attendance,
            employee=employee,
            check_utc=check_utc,
            checkin_origin='reader_finger',
            type_income=type_income,
        )

        message += f'asistencia nocturna abierta: {new_att.id}, {employee.name}, tipo={type_income}'
        return {'success': True, 'message': message, 'received': data}
    
    def action_create_asistencia(self, hr_attendance, employee, check_utc, checkin_origin, type_income=False):
        open_att = hr_attendance.create({
            'employee_id': employee.id,
            'check_in': check_utc,
            'create_lector': True,
            'checkin_origin': checkin_origin,
            'type_income': type_income if type_income else 'P',
        })
        return open_att
    
    def _create_temp_attendance_record(self, employee_id, check_date, notes):
        self.env['hr.temp.attendance'].sudo().create({
            'employee_id': employee_id,
            'check_date': check_date,
            'notes': notes,
        })
        
    def _block_previous_open_attendances(self, employee, check_utc, end_limit_day_time, end_limit_night_time, reason=None):
        hr_attendance = self.env['hr.attendance'].sudo()
        today_start = datetime.combine(check_utc.date(), time.min)

        open_atts = hr_attendance.search([
            ('employee_id', '=', employee.id),
            ('check_out', '=', False),
            ('blocked', '=', False),
            ('check_in', '<', today_start),
        ], order='check_in asc')

        if not open_atts:
            return hr_attendance.browse()

        reason = reason or 'Bloqueo automático por nueva marcación con asistencia anterior sin salida.'

        for att in open_atts:
            if employee.type_shift == 'night':
                default_checkout = datetime.combine(
                    att.check_in.date() + timedelta(days=1),
                    end_limit_night_time
                )
            else:
                default_checkout = datetime.combine(
                    att.check_in.date(),
                    end_limit_day_time
                )
                if default_checkout <= att.check_in:
                    default_checkout = att.check_in

            justification_text = att.justification + ' | ' if att.justification else ''
            justification_text += (
                f'{reason} '
                f'Salida asignada automáticamente: {default_checkout.strftime("%Y-%m-%d %H:%M:%S")}.'
            )

            att.write({
                'check_out': default_checkout,
                'checkout_origin': 'auto',
                'auto_checkout': True,
                'blocked': True,
                'no_checkout': True,
                'justification': justification_text,
            })

        return open_atts