from odoo import http, api, SUPERUSER_ID, models, re
from odoo.http import request
from odoo.exceptions import ValidationError
from datetime import datetime, timedelta, time
import pytz, math, odoo, logging
_logger = logging.getLogger(__name__)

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



    #------------------------------------------------------------------------------
    #HELPERS
    #------------------------------------------------------------------------------
    ARG_UTC_OFFSET = timedelta(hours=3)

    def _utc_to_ar_local(self, dt_utc):
        """
        Odoo guarda UTC naive.
        Convierte UTC naive a hora local Argentina naive.
        """
        return dt_utc - self.ARG_UTC_OFFSET

    def _ar_local_to_utc(self, dt_local):
        """
        Convierte hora Argentina naive a UTC naive para guardar en Odoo.
        """
        return dt_local + self.ARG_UTC_OFFSET

    def _day_checkout_deadline_utc(self, check_in_utc):
        """
        Turno día: salida máxima 23:59:59 hora Argentina
        del mismo día local de la entrada.
        """
        check_in_ar = self._utc_to_ar_local(check_in_utc)
        local_day = check_in_ar.date()

        deadline_ar = datetime.combine(local_day, time(23, 59, 59))
        return self._ar_local_to_utc(deadline_ar)

    def _night_checkout_deadline_utc(self, check_in_utc):
        """
        Turno noche: salida máxima 09:00 hora Argentina
        del día siguiente local a la entrada.
        """
        check_in_ar = self._utc_to_ar_local(check_in_utc)
        local_entry_day = check_in_ar.date()

        deadline_ar = datetime.combine(
            local_entry_day + timedelta(days=1),
            time(9, 0, 0)
        )
        return self._ar_local_to_utc(deadline_ar)

    def _auto_close_attendance(self, attendance, checkout_utc, reason):
        """
        Cierra automáticamente una asistencia abierta en el límite permitido.
        """
        if checkout_utc < attendance.check_in:
            checkout_utc = attendance.check_in

        justification_text = attendance.justification + ' | ' if attendance.justification else ''
        justification_text += reason

        attendance.write({
            'check_out': checkout_utc,
            'checkout_origin': 'auto',
            'auto_checkout': True,
            'blocked': True,
            'no_checkout': True,
            'justification': justification_text,
        })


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
                hr_employee = env['hr.employee'].sudo()
                employee = hr_employee.search([('id_lector', '=', employee_dni), ('state', '!=', 'inactive')], limit=1)
                message = f'ingreso: {check_utc.strftime("%Y-%m-%d %H:%M:%S")}--'
                dni, type_shift = _parse_shift_from_dni(employee_dni)
                content = {'success': True, 'message': message, 'received': data}
                type_income = 'P'  # Por defecto, marcado normal
                if open_method == 'FACE_RECOGNITION':
                    # Empleado fijo / rostro: lo tratamos como turno día.
                    # Entrada libre, salida máxima hasta 23:59 hora Argentina.
                    if not employee:
                        employee = hr_employee.create({
                            'id_lector': employee_dni,
                            'dni': employee_dni,
                            'name': employee_name,
                            'employee_type': 'employee',
                            'state': 'active',
                            'work_schedule_id': env['hr.work.schedule'].search([
                                ('type', '=', 'employee'),
                                ('state', '=', 'active')
                            ], limit=1).id,
                        })
                    # IMPORTANTE:
                    # Después de crear o encontrar el empleado, procesamos igual por tipo de turno.
                    # No abrimos asistencia directo acá, porque el turno noche debe validar si es entrada o salida.
                    if employee.type_shift == 'day':
                        content = self._process_day_shift_attendance(
                            employee=employee,
                            check_utc=check_utc,
                            data=data,
                            type_income=type_income,
                            origin='reader_face',
                        )

                    elif employee.type_shift == 'night':
                        content = self._process_night_shift_attendance(
                            employee=employee,
                            check_utc=check_utc,
                            data=data,
                            type_income=type_income,
                            origin='reader_face',
                        )

                    else:
                        content = {
                            'success': False,
                            'error': f"Empleado sin tipo de turno válido: {employee.name} ({employee.type_shift})",
                            'received': data,
                        }


                elif open_method == 'FINGERPRINT':
                    # Huella: eventual.
                    # N12345678 => turno noche
                    # 12345678  => turno día
                    if not employee:
                        employee = hr_employee.create({
                            'id_lector': employee_dni,
                            'dni': dni,
                            'name': employee_name,
                            'employee_type': 'eventual',
                            'type_shift': type_shift,
                            'state': 'active',
                        })

                        self._create_temp_attendance_record(
                            employee.id,
                            check_utc,
                            'Primera marcación de empleado eventual. Turno: %s' % type_shift
                        )

                    # IMPORTANTE:
                    # Después de crear o encontrar el empleado, procesamos igual por tipo de turno.
                    # No abrimos asistencia directo acá, porque el turno noche debe validar si es entrada o salida.
                    if employee.type_shift == 'day':
                        content = self._process_day_shift_attendance(
                            employee=employee,
                            check_utc=check_utc,
                            data=data,
                            type_income=type_income
                        )

                    elif employee.type_shift == 'night':
                        content = self._process_night_shift_attendance(
                            employee=employee,
                            check_utc=check_utc,
                            data=data,
                            type_income=type_income
                        )

                    else:
                        content = {
                            'success': False,
                            'error': f"Empleado sin tipo de turno válido: {employee.name} ({employee.type_shift})",
                            'received': data,
                        }

                else:
                    content = {
                        'success': False,
                        'error': f"openMethod no soportado: {open_method}",
                        'received': data,
                    }

                return content
            except ValidationError as ve:
                return {'success': False, 'error': str(ve), 'error_class': ve.__class__.__name__, 'received': data, 'status_code': 400}
            except Exception as e:
                # rollback explícito por si quedó algo a medio camino
                env.cr.rollback()
                return {'success': False, 'error': str(e), 'received': data, 'status_code': 500}
            


    def _process_day_shift_attendance(self, employee, check_utc, data, type_income, origin='reader_finger'):
        hr_attendance = self.env['hr.attendance'].sudo()
        message = f'ingreso: {check_utc.strftime("%Y-%m-%d %H:%M:%S")}--'

        check_ar = self._utc_to_ar_local(check_utc)
        local_day = check_ar.date()

        day_start_utc = self._ar_local_to_utc(datetime.combine(local_day, time.min))
        day_end_utc = self._ar_local_to_utc(datetime.combine(local_day, time(23, 59, 59)))

        attendance = hr_attendance.search([
            ('employee_id', '=', employee.id),
            ('check_in', '>=', day_start_utc),
            ('check_in', '<=', day_end_utc),
            ('blocked', '=', False),
        ], limit=1, order='check_in desc')

        if attendance:
            checkout_deadline = self._day_checkout_deadline_utc(attendance.check_in)
            checkout_value = check_utc
            exceeded_limit = False

            if check_utc > checkout_deadline:
                checkout_value = checkout_deadline
                exceeded_limit = True

            min_minutes = 60
            delta_minutes = (checkout_value - attendance.check_in).total_seconds() / 60.0

            if not attendance.check_out and delta_minutes < min_minutes:
                self._create_temp_attendance_record(
                    employee.id,
                    check_utc,
                    'Intento marcar la salida antes de %d minutos de la entrada (%s)' % (
                        min_minutes,
                        attendance.check_in.strftime("%Y-%m-%d %H:%M")
                    )
                )
                message += '--la salida debe ser al menos %d minutos después de la entrada (%s)' % (
                    min_minutes,
                    attendance.check_in.strftime("%Y-%m-%d %H:%M")
                )
                return {'success': False, 'error': message, 'received': data}

            if attendance.check_out:
                if checkout_value <= attendance.check_out:
                    message += (
                        f'marcación ignorada. La salida actual ya es mayor o igual: '
                        f'{attendance.check_out.strftime("%Y-%m-%d %H:%M:%S")}'
                    )
                    return {'success': True, 'message': message, 'received': data}

                vals = {
                    'check_out': checkout_value,
                    'checkout_origin': origin,
                    'auto_checkout': False,
                }

                if exceeded_limit:
                    vals.update({
                        'checkout_origin': 'auto',
                        'auto_checkout': True,
                        'blocked': True,
                        'no_checkout': True,
                        'justification': (
                            (attendance.justification + ' | ') if attendance.justification else ''
                        ) + 'Cierre automático: salida diurna excedió el límite de 23:59 hora Argentina.',
                    })

                attendance.write(vals)

                message += (
                    f'salida diurna actualizada: {attendance.id}, '
                    f'salida={checkout_value.strftime("%Y-%m-%d %H:%M:%S")}'
                )
                return {'success': True, 'message': message, 'received': data}

            vals = {
                'check_out': checkout_value,
                'checkout_origin': origin,
                'auto_checkout': False,
            }

            if exceeded_limit:
                vals.update({
                    'checkout_origin': 'auto',
                    'auto_checkout': True,
                    'blocked': True,
                    'no_checkout': True,
                    'justification': (
                        (attendance.justification + ' | ') if attendance.justification else ''
                    ) + 'Cierre automático: salida diurna excedió el límite de 23:59 hora Argentina.',
                })

            attendance.write(vals)

            message += (
                f'asistencia diurna cerrada: {attendance.id}, '
                f'salida={checkout_value.strftime("%Y-%m-%d %H:%M:%S")}'
            )
            return {'success': True, 'message': message, 'received': data}

        new_att = self.action_create_asistencia(
            hr_attendance=hr_attendance,
            employee=employee,
            check_utc=check_utc,
            checkin_origin=origin,
            type_income=type_income or 'P',
        )

        message += f'asistencia diurna abierta: {new_att.id}, {employee.name}'
        return {'success': True, 'message': message, 'received': data}

    def _process_night_shift_attendance(self, employee, check_utc, data, type_income, origin='reader_finger'):
        hr_attendance = self.env['hr.attendance'].sudo()
        message = f'ingreso: {check_utc.strftime("%Y-%m-%d %H:%M:%S")}--'

        check_ar = self._utc_to_ar_local(check_utc)
        open_att = hr_attendance.search([
            ('employee_id', '=', employee.id),
            ('check_out', '=', False),
            ('blocked', '=', False),
        ], limit=1, order='check_in desc')

        if open_att:
            checkout_deadline = self._night_checkout_deadline_utc(open_att.check_in)
            checkout_value = check_utc
            exceeded_limit = False

            if check_utc > checkout_deadline:
                checkout_value = checkout_deadline
                exceeded_limit = True

            min_minutes = 60
            delta_minutes = (checkout_value - open_att.check_in).total_seconds() / 60.0

            if delta_minutes < min_minutes:
                self._create_temp_attendance_record(
                    employee.id,
                    check_utc,
                    'Intento marcar la salida antes de %d minutos de la entrada (%s)' % (
                        min_minutes,
                        open_att.check_in.strftime("%Y-%m-%d %H:%M")
                    )
                )
                message += 'la salida debe ser al menos %d minutos después de la entrada (%s)' % (
                    min_minutes,
                    open_att.check_in.strftime("%Y-%m-%d %H:%M")
                )
                return {'success': False, 'error': message, 'received': data}

            vals = {
                'check_out': checkout_value,
                'checkout_origin': origin,
                'auto_checkout': False,
            }

            if exceeded_limit:
                vals.update({
                    'checkout_origin': 'auto',
                    'auto_checkout': True,
                    'blocked': True,
                    'no_checkout': True,
                    'justification': (
                        (open_att.justification + ' | ') if open_att.justification else ''
                    ) + 'Cierre automático: salida nocturna excedió el límite de 09:00 hora Argentina.',
                })

            open_att.write(vals)

            message += (
                f'asistencia nocturna cerrada: {open_att.id}, '
                f'salida={checkout_value.strftime("%Y-%m-%d %H:%M:%S")}'
            )
            return {'success': True, 'message': message, 'received': data}

        if check_ar.time() <= time(9, 0, 0):
            night_entry_day = check_ar.date() - timedelta(days=1)
        else:
            night_entry_day = check_ar.date()

        night_start_utc = self._ar_local_to_utc(datetime.combine(night_entry_day, time.min))
        night_end_utc = self._ar_local_to_utc(datetime.combine(night_entry_day, time(23, 59, 59)))

        attendance = hr_attendance.search([
            ('employee_id', '=', employee.id),
            ('check_in', '>=', night_start_utc),
            ('check_in', '<=', night_end_utc),
            ('check_out', '!=', False),
            ('blocked', '=', False),
        ], limit=1, order='check_in desc')

        if attendance:
            checkout_deadline = self._night_checkout_deadline_utc(attendance.check_in)
            checkout_value = check_utc
            exceeded_limit = False

            if check_utc > checkout_deadline:
                checkout_value = checkout_deadline
                exceeded_limit = True

            if checkout_value <= attendance.check_out:
                message += (
                    f'marcación ignorada. La salida actual ya es mayor o igual: '
                    f'{attendance.check_out.strftime("%Y-%m-%d %H:%M:%S")}'
                )
                return {'success': True, 'message': message, 'received': data}

            vals = {
                'check_out': checkout_value,
                'checkout_origin': origin,
                'auto_checkout': False,
            }

            if exceeded_limit:
                vals.update({
                    'checkout_origin': 'auto',
                    'auto_checkout': True,
                    'blocked': True,
                    'no_checkout': True,
                    'justification': (
                        (attendance.justification + ' | ') if attendance.justification else ''
                    ) + 'Cierre automático: salida nocturna excedió el límite de 09:00 hora Argentina.',
                })

            attendance.write(vals)

            message += (
                f'salida nocturna actualizada: {attendance.id}, '
                f'salida={checkout_value.strftime("%Y-%m-%d %H:%M:%S")}'
            )
            return {'success': True, 'message': message, 'received': data}

        if check_ar.time() <= time(9, 0, 0):
            self._create_temp_attendance_record(
                employee.id,
                check_utc,
                'Marca nocturna antes de las 09:00 sin asistencia abierta o cerrada para actualizar.'
            )
            message += 'no existe asistencia nocturna para cerrar o actualizar'
            return {'success': False, 'error': message, 'received': data}

        new_att = self.action_create_asistencia(
            hr_attendance=hr_attendance,
            employee=employee,
            check_utc=check_utc,
            checkin_origin=origin,
            type_income=type_income or 'P',
        )

        message += f'asistencia nocturna abierta: {new_att.id}, {employee.name}, tipo={type_income or "P"}'
        return {'success': True, 'message': message, 'received': data}
        
    def action_create_asistencia(self, hr_attendance, employee, check_utc, checkin_origin, type_income=False):
        vals = {
            'employee_id': employee.id,
            'check_in': check_utc,
            'create_lector': True,
            'checkin_origin': checkin_origin,
        }

        # 'P' es el valor por defecto que mandan todos los llamadores. Se
        # omite a propósito para que el cálculo de retraso marque solo
        # "Presente Tarde" cuando la marca llega fuera de tolerancia.
        if type_income and type_income != 'P':
            vals['type_income'] = type_income

        return hr_attendance.create(vals)
    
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