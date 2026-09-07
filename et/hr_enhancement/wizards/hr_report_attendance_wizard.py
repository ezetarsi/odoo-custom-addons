"""Reporte de asistencias en Excel: descarga manual y envío semanal.

El mismo armado sirve para las dos puntas. El cron no duplica nada: crea un
registro del asistente con el rango de la semana pasada y llama a los mismos
métodos que usa el botón, así lo que se manda por correo es exactamente lo
que se ve al descargarlo a mano.
"""

import base64
import io
import logging

from datetime import timedelta

import pytz
import xlsxwriter

from odoo import models, fields, api
from odoo.exceptions import ValidationError, UserError

from . import excel

_logger = logging.getLogger(__name__)

DEFAULT_TZ = 'America/Argentina/Buenos_Aires'


class HrReportAttendanceWizard(models.TransientModel):
    _name = 'hr.report.attendance.wizard'
    _description = 'Wizard para Exportar Asistencias a Excel'

    EMAIL_PARAM = 'hr_enhancement.attendance_report_email'
    DEFAULT_EMAIL = 'rrhh@sebigus.com.ar'

    date_start = fields.Date('Fecha inicio', required=True, default=fields.Date.context_today)
    date_end = fields.Date('Fecha fin', required=True, default=fields.Date.context_today)
    employee_ids = fields.Many2many(
        'hr.employee',
        string='Empleados',
    )
    employee_type = fields.Selection(
        string='Tipo de Empleado',
        selection=[('employee', 'Fijo'), ('eventual', 'Eventual'), ('all', 'Todos')], default='all'
    )
    employee_type_shift = fields.Selection(
        string='Turno Asignado',
        selection=[('day', 'Día'), ('night', 'Noche'), ('all', 'Todos')], default='all'
    )
    work_site = fields.Selection(
        string='Establecimiento',
        selection=[('all', 'Ambos'), ('LV', 'Lavalle'), ('DEP', 'Depósito')],
        default='all',
        help='Solo aplica a los fijos. Los eventuales son siempre de '
             'Depósito: no hay lectores de eventuales en Lavalle.'
    )

    # si selecciona employe_type debe limpiar el employee_ids
    @api.onchange('employee_type', 'employee_type_shift')
    def _onchange_employee_type(self):
        if self.employee_type != 'all':
            self.employee_ids = False

        # En Lavalle no hay eventuales: dejar el filtro en LV con el tipo en
        # Eventual daría un reporte vacío sin explicar por qué.
        if self.employee_type == 'eventual':
            self.work_site = 'all'

    # ==================================================================
    # ZONA HORARIA
    # ==================================================================
    def _report_tz(self):
        """Zona con la que se muestran las horas del reporte.

        Es la de la EMPRESA y no la del usuario: el cron corre como OdooBot,
        que normalmente no tiene zona cargada, y las horas del reporte
        semanal saldrían en UTC —tres horas corridas— mientras que las del
        mismo reporte bajado a mano saldrían bien.
        """
        tz_name = self.env.company.partner_id.tz or DEFAULT_TZ

        try:
            return pytz.timezone(tz_name)
        except pytz.UnknownTimeZoneError:
            return pytz.timezone(DEFAULT_TZ)

    def _to_local(self, dt):
        if not dt:
            return None

        return pytz.utc.localize(dt).astimezone(self._report_tz())

    # ==================================================================
    # SELECCIÓN DE REGISTROS
    # ==================================================================
    def _site_domain(self):
        """Filtro por establecimiento.

        A los eventuales no se les aplica: son todos de Depósito y su ficha
        puede no tener establecimiento cargado, así que filtrarlos por sede
        los dejaría afuera del reporte.

        Con "Depósito" y el tipo en Todos entran los fijos de Depósito MÁS
        los eventuales. Con "Lavalle" entran solo fijos, porque eventuales
        de Lavalle no hay.
        """
        if self.work_site == 'all' or self.employee_type == 'eventual':
            return []

        # Por el establecimiento de LA MARCA y no por el de la ficha, igual
        # que los listados de asistencia: el de Depósito que ese día fue a
        # Lavalle trabajó en Lavalle y ahí tiene que salir en el reporte.
        fijos_de_la_sede = [
            ('employee_type', '=', 'employee'),
            ('work_site_id.code', '=ilike', self.work_site),
        ]

        if self.work_site == 'LV' or self.employee_type == 'employee':
            return fijos_de_la_sede

        # Depósito con el tipo en Todos: fijos de la sede o cualquier eventual
        return ['|', ('employee_type', '=', 'eventual')] + \
               ['&'] + fijos_de_la_sede

    def _build_domain(self):
        self.ensure_one()

        if not self.date_start or not self.date_end:
            raise ValidationError("La Fecha de Inicio y Final es Requerido")

        if self.date_end < self.date_start:
            raise ValidationError(
                "La Fecha Final del reporte no puede ser menor a la Fecha de Inicio")

        # Se acota por `check_in_date`, el día local de la entrada. Antes se
        # comparaba `check_in` -que es UTC- contra una fecha, y Odoo la lee
        # como medianoche: el último día del rango entraba solo si la marca
        # era a las 00:00:00, o sea que en la práctica quedaba afuera.
        domain = [
            ('check_in_date', '>=', self.date_start),
            ('check_in_date', '<=', self.date_end),
        ]

        if self.employee_ids:
            domain.append(('employee_id', 'in', self.employee_ids.ids))

        if self.employee_type != 'all':
            domain.append(('employee_type', '=', self.employee_type))

        if self.employee_type_shift != 'all':
            domain.append(('employee_type_shift', '=', self.employee_type_shift))

        return domain + self._site_domain()

    def _fetch_attendances(self):
        return self.env['hr.attendance'].search(
            self._build_domain(), order="employee_id asc, check_in desc")

    def _scope_label(self):
        """Texto del alcance elegido, para el título y el asunto del correo."""
        self.ensure_one()

        tipos = dict(self._fields['employee_type'].selection)
        sedes = dict(self._fields['work_site'].selection)

        partes = [tipos.get(self.employee_type, 'Todos')]

        if self.employee_type != 'eventual' and self.work_site != 'all':
            partes.append(sedes.get(self.work_site))

        if self.employee_type_shift != 'all':
            partes.append('Turno %s' % dict(
                self._fields['employee_type_shift'].selection
            ).get(self.employee_type_shift))

        return ' · '.join(partes)

    # ==================================================================
    # ARMADO DEL EXCEL
    # ==================================================================
    SIN_AREA = 'Sin área asignada'

    # No se lee de la selección del campo: 'employee' viene del módulo nativo
    # y su etiqueta es "Employee". Acá al de planta se le dice fijo.
    TIPO_LABELS = {'employee': 'Fijo', 'eventual': 'Eventual'}

    def _totales(self, attendances):
        """Totales por empleado y por día, que alimentan hojas y gráficos."""
        por_empleado = {}
        por_dia = {}

        for att in attendances:
            emp = att.employee_id

            acumulado = por_empleado.setdefault(emp.id, {
                'id': emp.id,
                'name': emp.name or '—',
                'area': emp.work_area_id.name or self.SIN_AREA,
                'tipo': self.TIPO_LABELS.get(emp.employee_type, ''),
                'turno': dict(emp._fields['type_shift'].selection).get(
                    emp.type_shift, ''),
                # Los eventuales no tienen establecimiento cargado en la
                # ficha, pero fichan siempre en Depósito.
                'sede': emp.work_site_id.name or (
                    'Depósito' if emp.employee_type == 'eventual' else ''),
                'wh': 0.0, 'ot': 0.0, 'hh': 0.0, 'marcas': 0,
            })
            acumulado['wh'] += att.worked_hours or 0.0
            acumulado['ot'] += att.overtime or 0.0
            acumulado['hh'] += att.holiday_hours or 0.0
            acumulado['marcas'] += 1

            if att.check_in_date:
                dia = por_dia.setdefault(
                    att.check_in_date, {'wh': 0.0, 'ot': 0.0, 'hh': 0.0, 'marcas': 0})
                dia['wh'] += att.worked_hours or 0.0
                dia['ot'] += att.overtime or 0.0
                dia['hh'] += att.holiday_hours or 0.0
                dia['marcas'] += 1

        return por_empleado, por_dia

    def _build_workbook(self, attendances):
        """Devuelve el xlsx en bytes."""
        self.ensure_one()

        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output, {'in_memory': True})

        por_empleado, por_dia = self._totales(attendances)

        self._write_summary_sheet(workbook, por_empleado, por_dia)
        self._write_area_sheet(workbook, attendances, por_empleado)

        workbook.close()
        output.seek(0)

        return output.read()

    def _formatos_resumen(self, workbook):
        """Formatos de la hoja de resumen, con la paleta de la marca.

        Las horas se guardan como fracción de día y se muestran con
        `[h]:mm:ss`: son números, así que los gráficos las leen, y en
        pantalla se ven como 08:30:00. Escribirlas como texto dejaría todas
        las series del gráfico en cero.
        """
        def celda(bg=None, **extra):
            base = {'border': 1, 'border_color': excel.BORDE,
                    'valign': 'vcenter'}
            if bg:
                base['bg_color'] = bg
            base.update(extra)
            return workbook.add_format(base)

        def cabecera(bg):
            return workbook.add_format({
                'bold': True, 'font_color': '#FFFFFF', 'bg_color': bg,
                'border': 1, 'border_color': excel.BORDE,
                'align': 'center', 'valign': 'vcenter', 'text_wrap': True,
            })

        return {
            'titulo': workbook.add_format({
                'bold': True, 'font_size': 16, 'font_color': '#FFFFFF',
                'bg_color': excel.PURPURA, 'align': 'center',
                'valign': 'vcenter',
            }),
            'subtitulo': workbook.add_format({
                'bold': True, 'font_size': 12, 'font_color': excel.PURPURA,
                'bg_color': excel.PURPURA_SUAVE, 'align': 'center',
                'valign': 'vcenter',
            }),
            'rango': workbook.add_format({
                'italic': True, 'font_color': '#555555',
                'bg_color': excel.GRIS_BANDA, 'align': 'center',
                'valign': 'vcenter',
            }),
            'cab_texto': cabecera(excel.PURPURA),
            'cab_wh': cabecera(excel.TURQUESA),
            'cab_ot': cabecera(excel.NARANJA),
            'cab_hh': cabecera(excel.ROSA),
            'cab_marcas': cabecera(excel.PURPURA),
            'texto': [celda(align='left'), celda(excel.GRIS_BANDA, align='left')],
            'fecha': [celda(num_format='dddd dd/mm/yyyy', align='left'),
                      celda(excel.GRIS_BANDA, num_format='dddd dd/mm/yyyy', align='left')],
            # En el detalle el nombre del día ya está en su propia columna
            'fecha_corta': [celda(num_format='dd/mm/yyyy', align='right'),
                            celda(excel.GRIS_BANDA, num_format='dd/mm/yyyy', align='right')],
            'horas': [celda(num_format=excel.FORMATO_HORAS, align='right'),
                      celda(excel.GRIS_BANDA, num_format=excel.FORMATO_HORAS, align='right')],
            # Cantidad de marcas: entero, sin decimales
            'entero': [celda(num_format='0', align='right'),
                       celda(excel.GRIS_BANDA, num_format='0', align='right')],
            'total_texto': celda(excel.PURPURA_SUAVE, bold=True, align='left',
                                 font_color=excel.PURPURA),
            'total_wh': celda(excel.TURQUESA_SUAVE, bold=True, align='right',
                              num_format=excel.FORMATO_HORAS),
            'total_ot': celda(excel.NARANJA_SUAVE, bold=True, align='right',
                              num_format=excel.FORMATO_HORAS),
            'total_hh': celda(excel.ROSA_SUAVE, bold=True, align='right',
                              num_format=excel.FORMATO_HORAS),
            'total_entero': celda(excel.PURPURA_SUAVE, bold=True, align='right',
                                  num_format='0', font_color=excel.PURPURA),
            'vacio': celda(align='center', italic=True, font_color='#888888'),
        }

    def _write_summary_sheet(self, workbook, por_empleado, por_dia):
        """Hoja de resumen con los dos gráficos."""
        sheet = workbook.add_worksheet('Resumen')
        sheet.hide_gridlines(2)
        sheet.set_column(0, 0, 34)
        sheet.set_column(1, 3, 15)
        sheet.set_column(4, 4, 3)
        sheet.set_column(5, 5, 24)
        sheet.set_column(6, 8, 15)
        sheet.set_column(9, 9, 11)
        sheet.set_row(0, 30)
        sheet.set_row(1, 22)

        fmt = self._formatos_resumen(workbook)

        sheet.merge_range(0, 0, 0, 9, 'SEBIGUS SRL', fmt['titulo'])
        sheet.merge_range(1, 0, 1, 9, 'RESUMEN DE ASISTENCIAS', fmt['subtitulo'])
        sheet.merge_range(
            2, 0, 2, 9,
            'Del %s al %s  ·  %s' % (
                self.date_start.strftime('%d/%m/%Y'),
                self.date_end.strftime('%d/%m/%Y'),
                self._scope_label(),
            ),
            fmt['rango'])

        fila_cab = 4
        empleados = sorted(por_empleado.values(), key=lambda d: d['name'])
        dias = sorted(por_dia.items())

        if not empleados and not dias:
            sheet.merge_range(
                fila_cab, 0, fila_cab, 9,
                'No hay asistencias en el rango y el alcance elegidos.',
                fmt['vacio'])
            return

        # ---------------- Totales por empleado ----------------
        sheet.write(fila_cab, 0, 'EMPLEADO', fmt['cab_texto'])
        sheet.write(fila_cab, 1, 'H. TRABAJADAS', fmt['cab_wh'])
        sheet.write(fila_cab, 2, 'H. 50%', fmt['cab_ot'])
        sheet.write(fila_cab, 3, 'H. 100%', fmt['cab_hh'])
        # Alto propio para la cabecera: tiene `text_wrap` y con una sola
        # línea los títulos largos salen cortados ("H." en vez de "H.
        # TRABAJADAS").
        sheet.set_row(fila_cab, 30)

        for i, datos in enumerate(empleados):
            fila = fila_cab + 1 + i
            banda = i % 2
            sheet.write(fila, 0, datos['name'], fmt['texto'][banda])
            for col, clave in ((1, 'wh'), (2, 'ot'), (3, 'hh')):
                sheet.write_number(
                    fila, col, excel.horas_a_excel(datos[clave]),
                    fmt['horas'][banda])

        if empleados:
            fila = fila_cab + 1 + len(empleados)
            sheet.write(fila, 0, 'TOTAL (%s)'
                        % self._plural(len(empleados), 'empleado', 'empleados'),
                        fmt['total_texto'])
            for col, clave, estilo in ((1, 'wh', 'total_wh'),
                                       (2, 'ot', 'total_ot'),
                                       (3, 'hh', 'total_hh')):
                sheet.write_number(
                    fila, col,
                    excel.horas_a_excel(sum(d[clave] for d in empleados)),
                    fmt[estilo])

        # ---------------- Totales por día ----------------
        sheet.write(fila_cab, 5, 'FECHA', fmt['cab_texto'])
        sheet.write(fila_cab, 6, 'H. TRABAJADAS', fmt['cab_wh'])
        sheet.write(fila_cab, 7, 'H. 50%', fmt['cab_ot'])
        sheet.write(fila_cab, 8, 'H. 100%', fmt['cab_hh'])
        sheet.write(fila_cab, 9, 'MARCAS', fmt['cab_marcas'])

        for i, (dia, datos) in enumerate(dias):
            fila = fila_cab + 1 + i
            banda = i % 2
            sheet.write_datetime(fila, 5, dia, fmt['fecha'][banda])
            for col, clave in ((6, 'wh'), (7, 'ot'), (8, 'hh')):
                sheet.write_number(
                    fila, col, excel.horas_a_excel(datos[clave]),
                    fmt['horas'][banda])
            sheet.write_number(fila, 9, datos['marcas'], fmt['entero'][banda])

        if dias:
            fila = fila_cab + 1 + len(dias)
            sheet.write(fila, 5, 'TOTAL (%s)'
                        % self._plural(len(dias), 'día', 'días'),
                        fmt['total_texto'])
            for col, clave, estilo in ((6, 'wh', 'total_wh'),
                                       (7, 'ot', 'total_ot'),
                                       (8, 'hh', 'total_hh')):
                sheet.write_number(
                    fila, col,
                    excel.horas_a_excel(sum(d[clave] for _f, d in dias)),
                    fmt[estilo])
            sheet.write_number(
                fila, 9, sum(d['marcas'] for _f, d in dias), fmt['total_entero'])

        sheet.freeze_panes(fila_cab + 1, 0)

        self._insert_charts(workbook, sheet, fila_cab, len(empleados), len(dias))

    def _insert_charts(self, workbook, sheet, fila_cab, n_empleados, n_dias):
        """Gráficos nativos de Excel, no imágenes.

        Se arman con referencias a las celdas de esta misma hoja, así que
        siguen siendo legibles y se recalculan si alguien edita el archivo.
        Los colores de las series son los mismos que los de las cabeceras de
        cada columna, para poder leer tabla y gráfico sin buscar la leyenda.
        """
        primera = fila_cab + 1
        series = (
            ('H. Trabajadas', excel.TURQUESA),
            ('H. 50%', excel.NARANJA),
            ('H. 100%', excel.ROSA),
        )
        # El eje muestra las horas como hora y no como fracción de día, que
        # es como están guardadas para que el gráfico pueda leerlas.
        eje_horas = {'name': 'Horas', 'num_format': '[h]:mm'}

        # Deja lugar debajo de la tabla más larga y de su fila de totales
        fila_grafico = fila_cab + max(n_empleados, n_dias) + 4

        if n_empleados:
            ultima = fila_cab + n_empleados
            alto = max(320, 22 * n_empleados)

            chart_emp = workbook.add_chart({'type': 'column', 'subtype': 'stacked'})

            for i, (nombre, color) in enumerate(series):
                chart_emp.add_series({
                    'name': nombre,
                    'categories': ['Resumen', primera, 0, ultima, 0],
                    'values': ['Resumen', primera, 1 + i, ultima, 1 + i],
                    'fill': {'color': color},
                    'border': {'none': True},
                })

            chart_emp.set_title({
                'name': 'Horas por empleado',
                'name_font': {'color': excel.PURPURA, 'size': 13, 'bold': True},
            })
            chart_emp.set_y_axis(eje_horas)
            chart_emp.set_legend({'position': 'bottom'})
            chart_emp.set_chartarea({'border': {'none': True}})
            # Alto proporcional a la cantidad de empleados, con un piso: con
            # 40 personas un gráfico de tamaño fijo deja los nombres ilegibles.
            chart_emp.set_size({'width': 900, 'height': alto})

            sheet.insert_chart(fila_grafico, 0, chart_emp)

            # Debajo del anterior, que tiene alto variable (~20 px por fila)
            fila_grafico += alto // 20 + 2

        if n_dias:
            ultima = fila_cab + n_dias

            chart_dia = workbook.add_chart({'type': 'column', 'subtype': 'stacked'})

            for i, (nombre, color) in enumerate(series):
                chart_dia.add_series({
                    'name': nombre,
                    'categories': ['Resumen', primera, 5, ultima, 5],
                    'values': ['Resumen', primera, 6 + i, ultima, 6 + i],
                    'fill': {'color': color},
                    'border': {'none': True},
                })

            chart_dia.set_title({
                'name': 'Horas por día',
                'name_font': {'color': excel.PURPURA, 'size': 13, 'bold': True},
            })
            chart_dia.set_y_axis(eje_horas)
            chart_dia.set_legend({'position': 'bottom'})
            chart_dia.set_chartarea({'border': {'none': True}})
            chart_dia.set_size({'width': 900, 'height': 380})

            sheet.insert_chart(fila_grafico, 0, chart_dia)

    def _agrupar_por_area(self, por_empleado):
        """Empleados agrupados por su área habitual.

        Devuelve [(area, totales, [empleados])] ordenado por nombre de área,
        con "Sin área asignada" siempre al final: no es un área más, es una
        ficha a completar, y mezclada alfabéticamente se pierde de vista.
        """
        areas = {}

        for datos in por_empleado.values():
            area = areas.setdefault(datos['area'], {
                'wh': 0.0, 'ot': 0.0, 'hh': 0.0, 'marcas': 0, 'empleados': [],
            })

            for clave in ('wh', 'ot', 'hh', 'marcas'):
                area[clave] += datos[clave]

            area['empleados'].append(datos)

        for datos in areas.values():
            datos['empleados'].sort(key=lambda d: d['name'])

        return sorted(
            areas.items(),
            key=lambda kv: (kv[0] == self.SIN_AREA, kv[0].lower()))

    def _write_area_sheet(self, workbook, attendances, por_empleado):
        """Área -> empleado -> días, todo en una sola hoja desplegable.

        Reemplaza a la hoja de detalle plana: la misma información, pero
        colgada de su área en vez de repetida en columnas. Los empleados
        quedan en el nivel 1 del esquema y sus marcas en el 2, así que con
        los controles del margen se pasa del total del área a cómo trabajó
        cada uno de lunes a viernes sin cambiar de pestaña.
        """
        sheet = workbook.add_worksheet('Por Área')
        sheet.hide_gridlines(2)
        # Símbolos del esquema arriba del grupo, que es donde está el título
        sheet.outline_settings(True, False, False, True)
        # Los anchos los comparten las dos tablas de la hoja. Arriba:
        # A área, B empleados, C marcas, D-F horas. Abajo, en el detalle:
        # A jerarquía, B fecha, C entrada, D salida, E-G horas, H estado,
        # I tipo, J turno, K establecimiento.
        sheet.set_column(0, 0, 46)
        sheet.set_column(1, 1, 13)
        sheet.set_column(2, 3, 12)
        sheet.set_column(4, 7, 15)
        sheet.set_column(8, 9, 12)
        sheet.set_column(10, 10, 18)
        sheet.set_row(0, 30)
        sheet.set_row(1, 22)

        fmt = self._formatos_resumen(workbook)
        fmt_area, fmt_area_num, fmt_area_int = self._formatos_area(workbook)
        fmt_emp, fmt_emp_horas, fmt_emp_int = self._formatos_empleado(workbook)

        sheet.merge_range(0, 0, 0, 10, 'SEBIGUS SRL', fmt['titulo'])
        sheet.merge_range(1, 0, 1, 10, 'ASISTENCIAS POR ÁREA', fmt['subtitulo'])
        sheet.merge_range(
            2, 0, 2, 10,
            'Del %s al %s  ·  %s' % (
                self.date_start.strftime('%d/%m/%Y'),
                self.date_end.strftime('%d/%m/%Y'),
                self._scope_label(),
            ),
            fmt['rango'])

        areas = self._agrupar_por_area(por_empleado)

        if not areas:
            sheet.merge_range(
                4, 0, 4, 10,
                'No hay asistencias en el rango y el alcance elegidos.',
                fmt['vacio'])
            return

        # Las marcas de cada empleado. Acá el orden es ASCENDENTE porque la
        # sección se lee como una semana -lunes a viernes-, no como el
        # historial al revés que mostraba la hoja de detalle.
        marcas_por_empleado = {}
        for att in attendances:
            marcas_por_empleado.setdefault(att.employee_id.id, []).append(att)

        for lista in marcas_por_empleado.values():
            lista.sort(key=lambda a: (a.check_in is None, a.check_in))

        # ---------------- Totales por área ----------------
        fila_cab = 4
        for col, titulo, estilo in (
                (0, 'ÁREA', 'cab_texto'), (1, 'EMPLEADOS', 'cab_marcas'),
                (2, 'MARCAS', 'cab_marcas'), (3, 'H. TRABAJADAS', 'cab_wh'),
                (4, 'H. 50%', 'cab_ot'), (5, 'H. 100%', 'cab_hh')):
            sheet.write(fila_cab, col, titulo, fmt[estilo])

        # Las cabeceras tienen `text_wrap`: sin alto propio, la fila mide
        # una línea y los títulos largos salen cortados ("H.", "EMPLEAD").
        sheet.set_row(fila_cab, 30)

        for i, (area, datos) in enumerate(areas):
            fila = fila_cab + 1 + i
            banda = i % 2
            sheet.write(fila, 0, area, fmt['texto'][banda])
            sheet.write_number(fila, 1, len(datos['empleados']), fmt['entero'][banda])
            sheet.write_number(fila, 2, datos['marcas'], fmt['entero'][banda])
            for col, clave in ((3, 'wh'), (4, 'ot'), (5, 'hh')):
                sheet.write_number(
                    fila, col, excel.horas_a_excel(datos[clave]), fmt['horas'][banda])

        fila_total = fila_cab + 1 + len(areas)
        sheet.write(fila_total, 0, 'TOTAL (%s)'
                    % self._plural(len(areas), 'área', 'áreas'),
                    fmt['total_texto'])
        sheet.write_number(
            fila_total, 1, sum(len(d['empleados']) for _a, d in areas),
            fmt['total_entero'])
        sheet.write_number(
            fila_total, 2, sum(d['marcas'] for _a, d in areas), fmt['total_entero'])
        for col, clave, estilo in ((3, 'wh', 'total_wh'), (4, 'ot', 'total_ot'),
                                   (5, 'hh', 'total_hh')):
            sheet.write_number(
                fila_total, col,
                excel.horas_a_excel(sum(d[clave] for _a, d in areas)), fmt[estilo])

        self._insert_area_chart(workbook, sheet, fila_cab, len(areas))

        # ---------------- Detalle desplegable ----------------
        # Debajo del gráfico, que mide ~380 px (unos 19 px por fila)
        fila = fila_total + 24

        sheet.merge_range(fila, 0, fila, 10, 'DETALLE POR ÁREA', fmt['subtitulo'])
        fila += 1
        fila_cab_detalle = fila

        for col, titulo, estilo in (
                (0, 'ÁREA / EMPLEADO / DÍA', 'cab_texto'),
                (1, 'FECHA', 'cab_texto'),
                (2, 'ENTRADA', 'cab_texto'), (3, 'SALIDA', 'cab_texto'),
                (4, 'H. TRABAJADAS', 'cab_wh'), (5, 'H. 50%', 'cab_ot'),
                (6, 'H. 100%', 'cab_hh'), (7, 'ESTADO', 'cab_texto'),
                (8, 'TIPO', 'cab_texto'), (9, 'TURNO', 'cab_texto'),
                (10, 'ESTABLECIMIENTO', 'cab_texto')):
            sheet.write(fila, col, titulo, fmt[estilo])
        sheet.set_row(fila, 30)
        fila += 1

        estados = dict(
            self.env['hr.attendance']._fields['type_income'].selection)

        for area, datos in areas:
            # Las cantidades van en el texto y no en columnas propias: acá
            # las columnas son FECHA y ENTRADA, y un "7" debajo de ellas se
            # lee como un dato de la marca, no como el plantel del área.
            # Los totales en columna están en la tabla de arriba.
            sheet.write(
                fila, 0,
                '%s   ·   %s · %s'
                % (area,
                   self._plural(len(datos['empleados']), 'empleado', 'empleados'),
                   self._plural(datos['marcas'], 'marca', 'marcas')),
                fmt_area)
            for col in (1, 2, 3):
                sheet.write_blank(fila, col, None, fmt_area)
            for col, clave in ((4, 'wh'), (5, 'ot'), (6, 'hh')):
                sheet.write_number(
                    fila, col, excel.horas_a_excel(datos[clave]), fmt_area_num)
            for col in (7, 8, 9, 10):
                sheet.write_blank(fila, col, None, fmt_area)
            fila += 1

            for emp_datos in datos['empleados']:
                # `level: 1` cuelga al empleado de su área
                sheet.set_row(fila, None, None, {'level': 1})
                sheet.write(
                    fila, 0,
                    '   %s   ·   %s' % (
                        emp_datos['name'],
                        self._plural(emp_datos['marcas'], 'marca', 'marcas')),
                    fmt_emp)
                for col in (1, 2, 3):
                    sheet.write_blank(fila, col, None, fmt_emp)
                for col, clave in ((4, 'wh'), (5, 'ot'), (6, 'hh')):
                    sheet.write_number(
                        fila, col, excel.horas_a_excel(emp_datos[clave]),
                        fmt_emp_horas)
                sheet.write_blank(fila, 7, None, fmt_emp)
                sheet.write(fila, 8, emp_datos['tipo'], fmt_emp)
                sheet.write(fila, 9, emp_datos['turno'], fmt_emp)
                sheet.write(fila, 10, emp_datos['sede'], fmt_emp)
                fila += 1

                marcas = marcas_por_empleado.get(emp_datos['id'], [])

                for i, att in enumerate(marcas):
                    # `level: 2`: los días cuelgan del empleado
                    banda = i % 2
                    sheet.set_row(fila, None, None, {'level': 2})
                    sheet.write(fila, 0, '      %s' % self._etiqueta_dia(att),
                                fmt['texto'][banda])

                    if att.check_in_date:
                        sheet.write_datetime(fila, 1, att.check_in_date,
                                             fmt['fecha_corta'][banda])
                    else:
                        sheet.write_blank(fila, 1, None, fmt['texto'][banda])

                    ci = self._to_local(att.check_in)
                    co = self._to_local(att.check_out)
                    sheet.write(fila, 2, ci.strftime('%H:%M:%S') if ci else '',
                                fmt['texto'][banda])
                    sheet.write(fila, 3, co.strftime('%H:%M:%S') if co else '—',
                                fmt['texto'][banda])

                    for col, valor in ((4, att.worked_hours), (5, att.overtime),
                                       (6, att.holiday_hours)):
                        sheet.write_number(
                            fila, col, excel.horas_a_excel(valor or 0.0),
                            fmt['horas'][banda])

                    sheet.write(fila, 7, estados.get(att.type_income, ''),
                                fmt['texto'][banda])
                    for col in (8, 9, 10):
                        sheet.write_blank(fila, col, None, fmt['texto'][banda])
                    fila += 1

        # Sin `freeze_panes`: la hoja tiene el resumen, el gráfico y el
        # detalle apilados, así que congelar la cabecera del detalle dejaba
        # fijas las ~43 filas de arriba y una franja mínima para scrollear.
        # Para que las cabeceras se repitan al imprimir se usa `repeat_rows`,
        # que no ocupa pantalla.
        sheet.repeat_rows(fila_cab_detalle)

    def _plural(self, cantidad, singular, plural):
        return '%s %s' % (cantidad, singular if cantidad == 1 else plural)

    def _etiqueta_dia(self, attendance):
        """Solo el nombre del día. La fecha va en su propia columna."""
        return dict(attendance._fields['day_of_week'].selection).get(
            attendance.day_of_week, '') or '—'

    def _formatos_area(self, workbook):
        """Fila de área: la más marcada, en el púrpura de la marca."""
        base = {
            'bold': True, 'bg_color': excel.PURPURA_SUAVE,
            'font_color': excel.PURPURA, 'border': 1,
            'border_color': excel.BORDE, 'valign': 'vcenter',
        }

        return (
            workbook.add_format(dict(base, align='left')),
            workbook.add_format(dict(base, align='right',
                                     num_format=excel.FORMATO_HORAS)),
            workbook.add_format(dict(base, align='right', num_format='0')),
        )

    def _formatos_empleado(self, workbook):
        """Fila de empleado: un escalón por debajo del área."""
        base = {
            'bold': True, 'bg_color': excel.TURQUESA_SUAVE, 'border': 1,
            'border_color': excel.BORDE, 'valign': 'vcenter',
        }

        return (
            workbook.add_format(dict(base, align='left')),
            workbook.add_format(dict(base, align='right',
                                     num_format=excel.FORMATO_HORAS)),
            workbook.add_format(dict(base, align='right', num_format='0')),
        )

    def _insert_area_chart(self, workbook, sheet, fila_cab, n_areas):
        if not n_areas:
            return

        chart = workbook.add_chart({'type': 'column', 'subtype': 'stacked'})

        for i, (nombre, color) in enumerate((
                ('H. Trabajadas', excel.TURQUESA),
                ('H. 50%', excel.NARANJA),
                ('H. 100%', excel.ROSA))):
            chart.add_series({
                'name': nombre,
                'categories': ['Por Área', fila_cab + 1, 0, fila_cab + n_areas, 0],
                # Columnas D, E y F: A es el área, B empleados y C marcas
                'values': ['Por Área', fila_cab + 1, 3 + i, fila_cab + n_areas, 3 + i],
                'fill': {'color': color},
                'border': {'none': True},
            })

        chart.set_title({
            'name': 'Horas por área',
            'name_font': {'color': excel.PURPURA, 'size': 13, 'bold': True},
        })
        chart.set_y_axis({'name': 'Horas', 'num_format': '[h]:mm'})
        chart.set_legend({'position': 'bottom'})
        chart.set_chartarea({'border': {'none': True}})
        chart.set_size({'width': 900, 'height': 380})

        sheet.insert_chart(fila_cab + n_areas + 3, 0, chart)

    def _crear_adjunto(self, contenido, nombre):
        return self.env['ir.attachment'].create({
            'name': nombre,
            'type': 'binary',
            'datas': base64.b64encode(contenido),
            'store_fname': nombre,
            'mimetype': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        })

    def _nombre_archivo(self):
        return 'reporte_asistencia_%s_%s.xlsx' % (
            self.date_start.strftime('%Y%m%d'),
            self.date_end.strftime('%Y%m%d'),
        )

    # ==================================================================
    # ACCIONES
    # ==================================================================
    def action_generar_excel(self):
        self.ensure_one()

        attendances = self._fetch_attendances()
        attachment = self._crear_adjunto(
            self._build_workbook(attendances), self._nombre_archivo())

        return {
            'type': 'ir.actions.act_url',
            'url': f'/web/content/{attachment.id}?download=true',
            'target': 'self'
        }

    def action_enviar_email(self):
        """Manda por correo el reporte del rango y alcance elegidos."""
        self.ensure_one()

        destinatario = self._destinatario()
        enviados = self._enviar_reporte(destinatario)

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Reporte enviado',
                'message': 'Se envió el reporte a %s con %s asistencias.'
                           % (destinatario, enviados),
                'type': 'success',
                'sticky': False,
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }

    def _destinatario(self):
        correo = (self.env['ir.config_parameter'].sudo().get_param(
            self.EMAIL_PARAM) or self.DEFAULT_EMAIL).strip()

        if not correo:
            raise UserError(
                'No hay un correo configurado para el reporte de asistencias. '
                'Se carga en Ajustes > RRHH.'
            )

        return correo

    def _enviar_reporte(self, destinatario):
        """Arma el Excel y lo manda. Devuelve cuántas asistencias entraron."""
        self.ensure_one()

        attendances = self._fetch_attendances()
        attachment = self._crear_adjunto(
            self._build_workbook(attendances), self._nombre_archivo())

        por_empleado, por_dia = self._totales(attendances)

        totales = {
            'wh': sum(d['wh'] for d in por_empleado.values()),
            'ot': sum(d['ot'] for d in por_empleado.values()),
            'hh': sum(d['hh'] for d in por_empleado.values()),
        }

        asunto = 'Reporte de asistencias %s a %s (%s)' % (
            self.date_start.strftime('%d/%m/%Y'),
            self.date_end.strftime('%d/%m/%Y'),
            self._scope_label(),
        )

        cuerpo = """
<div style="font-family:Arial,sans-serif;font-size:13px;">
  <p>Reporte de asistencias del <b>%(desde)s</b> al <b>%(hasta)s</b>.</p>
  <p>Alcance: %(alcance)s</p>
  <table cellpadding="6" cellspacing="0"
         style="border-collapse:collapse;border:1px solid #ccc;">
    <tr style="background:#DDEBF7;">
      <th style="border:1px solid #ccc;text-align:left;">Empleados</th>
      <th style="border:1px solid #ccc;text-align:left;">Marcas</th>
      <th style="border:1px solid #ccc;text-align:left;">H. trabajadas</th>
      <th style="border:1px solid #ccc;text-align:left;">H. 50%%</th>
      <th style="border:1px solid #ccc;text-align:left;">H. 100%%</th>
    </tr>
    <tr>
      <td style="border:1px solid #ccc;">%(empleados)s</td>
      <td style="border:1px solid #ccc;">%(marcas)s</td>
      <td style="border:1px solid #ccc;">%(wh)s</td>
      <td style="border:1px solid #ccc;">%(ot)s</td>
      <td style="border:1px solid #ccc;">%(hh)s</td>
    </tr>
  </table>
  <p>El detalle y los gráficos van en el Excel adjunto.</p>
</div>
        """ % {
            'desde': self.date_start.strftime('%d/%m/%Y'),
            'hasta': self.date_end.strftime('%d/%m/%Y'),
            'alcance': self._scope_label(),
            'empleados': len(por_empleado),
            'marcas': len(attendances),
            'wh': excel.float_to_hhmmss(totales['wh']),
            'ot': excel.float_to_hhmmss(totales['ot']),
            'hh': excel.float_to_hhmmss(totales['hh']),
        }

        self.env['mail.mail'].sudo().create({
            'subject': asunto,
            'body_html': cuerpo,
            'email_to': destinatario,
            'attachment_ids': [(4, attachment.id)],
            'auto_delete': False,
        }).send()

        _logger.info(
            'Reporte de asistencias %s a %s enviado a %s (%s asistencias).',
            self.date_start, self.date_end, destinatario, len(attendances))

        return len(attendances)

    # ==================================================================
    # ENVÍO SEMANAL AUTOMÁTICO
    # ==================================================================
    @api.model
    def _semana_anterior(self):
        """Lunes a viernes de la semana pasada.

        Se calcula desde hoy y no desde "hace 7 días" para que dé lo mismo
        aunque el cron se atrase: si corre un martes porque el servidor
        estuvo caído el lunes, sigue mandando la misma semana.
        """
        hoy = fields.Date.context_today(self)
        lunes_de_esta_semana = hoy - timedelta(days=hoy.weekday())
        lunes = lunes_de_esta_semana - timedelta(days=7)

        return lunes, lunes + timedelta(days=4)

    @api.model
    def _cron_send_weekly_report(self):
        """Manda el reporte de la semana pasada al correo configurado."""
        desde, hasta = self._semana_anterior()

        wizard = self.create({
            'date_start': desde,
            'date_end': hasta,
            'employee_type': 'all',
            'employee_type_shift': 'all',
            'work_site': 'all',
        })

        return wizard._enviar_reporte(wizard._destinatario())
