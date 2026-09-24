# -*- coding: utf-8 -*-
"""Reportes para liquidar: quincena de eventuales y horas extra de fijos.

Dos entradas de menú y un solo motor. Lo único que cambia entre ellos es el
período -la quincena del calendario contra el mes de liquidación, que va del
21 al 20-, a quién alcanzan y qué columnas se muestran. El resto -filtros,
cuentas y armado del Excel- es lo mismo, y tenerlo dos veces significaría
arreglar cada cosa dos veces.

Es otro reporte que el de `hr_report_attendance_wizard`: aquel mide
comportamiento -llegadas tarde, ausencias injustificadas, gráficos por área-
y este sirve para pagar. Por eso acá va todo en una sola hoja, agrupada por
persona: plegada es la lista para liquidar y desplegada es el respaldo, día
por día, de cada total.
"""

import base64
import calendar
import io
import logging

from datetime import date

import xlsxwriter

from odoo import models, fields, api
from odoo.exceptions import UserError

from . import excel

_logger = logging.getLogger(__name__)

# El mes de liquidación de horas extra no es el del calendario: arranca el 21
# y termina el 20 del mes siguiente. Elegir "Febrero" es pedir del 21/02 al
# 20/03.
DIA_CORTE_EXTRA = 21

MESES = [
    ('1', 'Enero'), ('2', 'Febrero'), ('3', 'Marzo'), ('4', 'Abril'),
    ('5', 'Mayo'), ('6', 'Junio'), ('7', 'Julio'), ('8', 'Agosto'),
    ('9', 'Septiembre'), ('10', 'Octubre'), ('11', 'Noviembre'),
    ('12', 'Diciembre'),
]

# La quincena de los eventuales es del 1 al 15 y del 16 a fin de mes. El
# segundo tramo no tiene un día fijo a propósito: febrero termina el 28 y
# enero el 31, y cortar el 30 dejaría un día sin liquidar.
QUINCENAS = [
    ('1', '1ª quincena (1 al 15)'),
    ('2', '2ª quincena (16 a fin de mes)'),
]


class HrReportLiquidationWizard(models.TransientModel):
    _name = 'hr.report.liquidation.wizard'
    _description = 'Reportes de liquidación: quincena de eventuales y horas extra'

    # El menú fija el modo y no se elige acá: son dos reportes distintos,
    # no dos variantes del mismo. Queda en el formulario, invisible, porque
    # de él salen el período, el tipo de empleado y las columnas.
    period_mode = fields.Selection(
        selection=[
            ('quincena', 'Quincena de eventuales'),
            ('extra', 'Horas extra de fijos'),
        ],
        string='Reporte',
        default='quincena',
        required=True,
    )

    # El año se elige, pero solo hacia atrás: el que corre y el anterior.
    #
    # Hace falta el anterior porque en enero se liquida la 2ª quincena de
    # diciembre y el mes del 21/12 al 20/01, que son del año pasado. Más
    # atrás no se ofrece: liquidar es una tarea del mes en curso, y un año
    # viejo elegido por error saca el reporte de un período ya pagado.
    anio = fields.Selection(
        selection='_selection_anio',
        string='Año',
        required=True,
        default=lambda self: str(fields.Date.context_today(self).year),
    )
    mes = fields.Selection(
        selection=MESES,
        string='Mes',
        required=True,
        default=lambda self: str(fields.Date.context_today(self).month),
    )
    quincena = fields.Selection(
        selection=QUINCENAS,
        string='Quincena',
        default=lambda self: (
            '1' if fields.Date.context_today(self).day <= 15 else '2'),
    )

    # El rango sale del período y se muestra en el formulario: sin verlo, un
    # reporte de "Febrero" que en realidad va hasta el 20 de marzo se presta
    # a que alguien liquide el mes equivocado sin enterarse.
    date_start = fields.Date(
        string='Desde', compute='_compute_periodo', store=False)
    date_end = fields.Date(
        string='Hasta', compute='_compute_periodo', store=False)

    todos = fields.Boolean(
        string='Todos los empleados',
        default=True,
        help='Sin tildar se eligen uno por uno. Alcanza a los que entren '
             'además por establecimiento y turno.',
    )
    employee_ids = fields.Many2many('hr.employee', string='Empleados')

    work_site = fields.Selection(
        selection=[('all', 'Ambos'), ('LV', 'Lavalle'), ('DEP', 'Depósito')],
        string='Establecimiento',
        default='DEP',
        required=True,
        help='Por el establecimiento de la MARCA y no por el de la ficha: '
             'el de Depósito que ese día fue a Lavalle trabajó en Lavalle.',
    )
    employee_type_shift = fields.Selection(
        selection=[('all', 'Todos'), ('day', 'Día'), ('night', 'Noche')],
        string='Turno',
        default='all',
        required=True,
    )

    @api.model
    def _selection_anio(self):
        """El año en curso y el anterior, en ese orden.

        Se arma con la fecha de hoy y no con una lista fija para que no haya
        que tocar el código cada enero.
        """
        actual = fields.Date.context_today(self).year

        return [(str(actual), str(actual)), (str(actual - 1), str(actual - 1))]

    # ==================================================================
    # PERÍODO
    # ==================================================================
    @api.depends('period_mode', 'anio', 'mes', 'quincena')
    def _compute_periodo(self):
        for wizard in self:
            wizard.date_start, wizard.date_end = wizard._rango()

    def _rango(self):
        """Fechas del período elegido.

        Devuelve el día local de entrada, que es por donde se filtran las
        asistencias: `check_in_date`.
        """
        if not (self.anio and self.mes):
            return False, False

        anio, mes = int(self.anio), int(self.mes)

        if self.period_mode == 'extra':
            # Del 21 al 20 del mes siguiente. En diciembre el cierre cae en
            # enero del año que viene.
            mes_siguiente = mes % 12 + 1
            anio_siguiente = anio + (1 if mes == 12 else 0)

            return (date(anio, mes, DIA_CORTE_EXTRA),
                    date(anio_siguiente, mes_siguiente, DIA_CORTE_EXTRA - 1))

        if self.quincena == '2':
            ultimo = calendar.monthrange(anio, mes)[1]

            return date(anio, mes, 16), date(anio, mes, ultimo)

        return date(anio, mes, 1), date(anio, mes, 15)

    def _employee_type(self):
        """A quién alcanza cada reporte.

        Va atado al modo y no es elegible: la quincena es la forma en que se
        le paga al eventual, y el mes del 21 al 20 es la del fijo. Cruzarlos
        daría un período que nadie liquida.
        """
        return 'eventual' if self.period_mode == 'quincena' else 'employee'

    # ==================================================================
    # SELECCIÓN DE REGISTROS
    # ==================================================================
    def _build_domain(self):
        self.ensure_one()

        desde, hasta = self._rango()

        if not (desde and hasta):
            raise UserError('Elegí el año y el mes del reporte.')

        if not self.todos and not self.employee_ids:
            raise UserError(
                'Elegí los empleados o tildá "Todos los empleados".')

        # Por `check_in_date`, el día local de la entrada: comparar contra
        # `check_in`, que es UTC, deja afuera el último día del rango.
        domain = [
            ('check_in_date', '>=', desde),
            ('check_in_date', '<=', hasta),
            ('employee_type', '=', self._employee_type()),
        ]

        if not self.todos:
            domain.append(('employee_id', 'in', self.employee_ids.ids))

        if self.employee_type_shift != 'all':
            domain.append(
                ('employee_type_shift', '=', self.employee_type_shift))

        if self.work_site != 'all':
            domain.append(('work_site_id.code', '=ilike', self.work_site))

        return domain

    def _fetch_attendances(self):
        return self.env['hr.attendance'].search(
            self._build_domain(), order='employee_id asc, check_in asc')

    # ==================================================================
    # CUENTAS
    # ==================================================================
    def _totales(self, attendances):
        """Una entrada por empleado, con sus marcas y sus sumas.

        Los días se cuentan por FECHA y no por marca: el que ficha dos veces
        el mismo día -turno partido, o una corrección- trabajó un día, no
        dos. Las ausencias no suman día: son jornadas que no se trabajaron.
        """
        ausencias = self.env['hr.attendance'].ABSENCE_INCOME_TYPES
        por_empleado = {}

        for att in attendances:
            empleado = att.employee_id

            datos = por_empleado.setdefault(empleado.id, {
                'name': empleado.name or '',
                'marcas': [],
                'dias': set(),
                'wh': 0.0, 'ot': 0.0, 'hh': 0.0, 'late': 0.0,
            })

            datos['marcas'].append(att)
            datos['wh'] += att.worked_hours or 0.0
            datos['ot'] += att.overtime or 0.0
            datos['hh'] += att.holiday_hours or 0.0
            datos['late'] += att.hours_late or 0.0

            if att.check_in_date and att.type_income not in ausencias:
                datos['dias'].add(att.check_in_date)

        return sorted(por_empleado.values(), key=lambda d: d['name'].upper())

    # ==================================================================
    # ARMADO DEL EXCEL
    # ==================================================================
    def _titulo(self):
        if self.period_mode == 'extra':
            return 'HORAS EXTRA · PERSONAL FIJO'

        return 'QUINCENA · EVENTUALES'

    def _nombre_hoja(self):
        return 'Horas extra' if self.period_mode == 'extra' else 'Quincena'

    def _linea_periodo(self):
        desde, hasta = self._rango()
        sedes = dict(self._fields['work_site'].selection)
        turnos = dict(self._fields['employee_type_shift'].selection)

        partes = [
            'Del %s al %s' % (desde.strftime('%d/%m/%Y'),
                              hasta.strftime('%d/%m/%Y')),
            '%s %s' % (dict(MESES)[self.mes], self.anio),
            'Establecimiento: %s' % sedes.get(self.work_site),
        ]

        if self.employee_type_shift != 'all':
            partes.append('Turno %s' % turnos.get(self.employee_type_shift))

        if not self.todos:
            partes.append('%s empleados elegidos' % len(self.employee_ids))

        return '     ·     '.join(partes)

    def _columnas_hoja(self):
        """(etiqueta, clave, tipo, ancho) de cada columna.

        Son las mismas en los dos reportes: lo único que cambia entre ellos
        es el período y a quién alcanzan.

        Las columnas de horas son las que se suman: en la fila de la persona
        llevan su total y en la del día, lo de ese día.

        Las únicas horas que se muestran son las extra, al 50% y al 100%.
        Las trabajadas y las de retraso quedaron afuera a pedido: no se
        liquidan acá y hacían la tabla más ancha sin sumar nada. Se siguen
        calculando y se ven en el listado de asistencias y en el reporte de
        asistencias.
        """
        return [
            ('EMPLEADO / DÍA', 'jerarquia', 'texto', 46),
            ('FECHA', 'fecha', 'fecha', 12),
            ('ENTRADA', 'entrada', 'centro', 10),
            ('SALIDA', 'salida', 'centro', 10),
            ('HS. AL 50%', 'ot', 'horas', 14),
            ('HS. AL 100%', 'hh', 'horas', 14),
        ]

    def _formatos(self, workbook):
        """Formatos del Excel, con la paleta del módulo.

        Las horas se guardan como fracción de día y se muestran con
        `[h]:mm:ss`: quedan como números, así que se pueden sumar en la
        planilla. Escritas como texto, cualquier control que quiera hacer
        RRHH sobre el archivo daría cero.
        """
        def celda(extra=None, gris=False):
            base = {'border': 1, 'border_color': excel.BORDE,
                    'valign': 'vcenter', 'font_size': 10}

            if gris:
                base['bg_color'] = excel.GRIS_BANDA

            base.update(extra or {})

            return workbook.add_format(base)

        def persona(extra=None):
            base = {'bold': True, 'font_size': 11,
                    'bg_color': excel.TURQUESA_SUAVE, 'border': 1,
                    'border_color': excel.TURQUESA, 'valign': 'vcenter'}
            base.update(extra or {})

            return workbook.add_format(base)

        def total(extra=None):
            base = {'bold': True, 'font_size': 11,
                    'bg_color': excel.PURPURA, 'font_color': 'white',
                    'border': 1, 'border_color': excel.PURPURA,
                    'valign': 'vcenter'}
            base.update(extra or {})

            return workbook.add_format(base)

        return {
            'titulo': workbook.add_format({
                'bold': True, 'font_size': 16, 'bg_color': excel.PURPURA,
                'font_color': 'white', 'align': 'center',
                'valign': 'vcenter'}),
            'periodo': workbook.add_format({
                'font_size': 10, 'bg_color': excel.PURPURA_SUAVE,
                'font_color': excel.PURPURA, 'align': 'center',
                'valign': 'vcenter'}),
            'cab': workbook.add_format({
                'bold': True, 'font_size': 10, 'bg_color': excel.PURPURA,
                'font_color': 'white', 'border': 1,
                'border_color': excel.PURPURA, 'align': 'center',
                'valign': 'vcenter', 'text_wrap': True}),
            'texto': [celda(), celda(gris=True)],
            'centro': [celda({'align': 'center'}),
                       celda({'align': 'center'}, gris=True)],
            'fecha': [celda({'align': 'center', 'num_format': 'dd/mm/yyyy'}),
                      celda({'align': 'center', 'num_format': 'dd/mm/yyyy'},
                            gris=True)],
            'horas': [celda({'align': 'right',
                             'num_format': excel.FORMATO_HORAS}),
                      celda({'align': 'right',
                             'num_format': excel.FORMATO_HORAS}, gris=True)],
            'empleado': persona(),
            'empleado_horas': persona({'align': 'right',
                                       'num_format': excel.FORMATO_HORAS}),
            'total': total(),
            'total_horas': total({'align': 'right',
                                  'num_format': excel.FORMATO_HORAS}),
        }

    def _build_workbook(self, attendances):
        """Devuelve el xlsx en bytes."""
        self.ensure_one()

        salida = io.BytesIO()
        workbook = xlsxwriter.Workbook(salida, {'in_memory': True})

        self._write_hoja(workbook, self._totales(attendances))

        workbook.close()
        salida.seek(0)

        return salida.read()

    def _write_hoja(self, workbook, por_empleado):
        """Todo en una hoja: la persona y, colgando, sus días.

        Una sola hoja y no un resumen aparte porque son la misma cosa mirada
        con distinto zoom: plegando los días queda exactamente el resumen, y
        mantener las dos por separado obliga a cuadrarlas entre sí.

        Los días se pliegan con el signo de la izquierda de cada persona, y
        con los botones 1 y 2 de arriba a la izquierda se pliega o despliega
        todo de una.
        """
        sheet = workbook.add_worksheet(self._nombre_hoja())
        fmt = self._formatos(workbook)
        columnas = self._columnas_hoja()
        ultima = len(columnas) - 1

        contexto = {'fmt': fmt, 'tz': excel.zona_horaria(self.env)}

        # Título y período, centrados sobre todo el ancho de la tabla.
        sheet.merge_range(0, 0, 0, ultima, self._titulo(), fmt['titulo'])
        sheet.set_row(0, 34)
        sheet.merge_range(1, 0, 1, ultima, self._linea_periodo(),
                          fmt['periodo'])
        sheet.set_row(1, 22)

        fila_cab = 3

        for col, (etiqueta, _clave, _tipo, ancho) in enumerate(columnas):
            sheet.set_column(col, col, ancho)
            sheet.write(fila_cab, col, etiqueta, fmt['cab'])

        sheet.set_row(fila_cab, 28)

        # El signo para plegar va sobre la fila de la persona. Por defecto
        # Excel lo pone debajo del grupo, o sea en el último día, que es
        # justo donde nadie lo busca.
        sheet.outline_settings(True, False, False, False)

        fila = fila_cab + 1
        totales = dict((clave, 0.0)
                       for _et, clave, tipo, _an in columnas if tipo == 'horas')
        dias_totales = 0

        for datos in por_empleado:
            dias = len(datos['dias'])
            dias_totales += dias
            fila = self._write_persona(sheet, fila, columnas, datos, dias,
                                       contexto, totales)

        self._write_total(sheet, fila, columnas, len(por_empleado),
                          dias_totales, totales, fmt)

        sheet.freeze_panes(fila_cab + 1, 0)

        # Para imprimir: apaisado, todo el ancho en una hoja y la cabecera
        # repetida en cada página.
        sheet.set_landscape()
        sheet.fit_to_pages(1, 0)
        sheet.repeat_rows(fila_cab)

    def _write_persona(self, sheet, fila, columnas, datos, dias, contexto,
                       totales):
        """La fila de la persona y, debajo, sus días. Devuelve la fila libre."""
        fmt = contexto['fmt']

        sheet.write(fila, 0, '%s     ·     %s' % (
            datos['name'],
            self._plural(dias, 'día trabajado', 'días trabajados'),
        ), fmt['empleado'])
        sheet.set_row(fila, 20)

        for col, (_et, clave, tipo, _an) in enumerate(columnas):
            if col == 0:
                continue

            if tipo == 'horas':
                sheet.write_number(fila, col,
                                   excel.horas_a_excel(datos[clave]),
                                   fmt['empleado_horas'])
                totales[clave] += datos[clave]
            else:
                sheet.write_blank(fila, col, None, fmt['empleado'])

        fila += 1

        for i, att in enumerate(self._marcas_a_mostrar(datos)):
            # `level: 1` cuelga el día de la persona
            sheet.set_row(fila, None, None, {'level': 1})

            for col, (_et, clave, tipo, _an) in enumerate(columnas):
                self._write_celda(sheet, fila, col, clave, tipo, att,
                                  contexto, i % 2)

            fila += 1

        return fila

    def _marcas_a_mostrar(self, datos):
        """Qué días se listan debajo de cada persona: los trabajados.

        Una falta o una licencia no tienen horario ni horas extra, así que
        con estas columnas quedarían como una fila entera en blanco. La
        cuenta de días de la fila de la persona ya dice cuántos trabajó.
        """
        ausencias = self.env['hr.attendance'].ABSENCE_INCOME_TYPES

        return [att for att in datos['marcas']
                if att.type_income not in ausencias]

    def _write_celda(self, sheet, fila, col, clave, tipo, att, contexto, banda):
        fmt = contexto['fmt']

        if clave == 'jerarquia':
            sheet.write(fila, col, '        %s' % self._etiqueta_dia(att),
                        fmt['texto'][banda])

        elif clave == 'fecha':
            if att.check_in_date:
                sheet.write_datetime(fila, col, att.check_in_date,
                                     fmt['fecha'][banda])
            else:
                sheet.write_blank(fila, col, None, fmt['texto'][banda])

        elif clave in ('entrada', 'salida'):
            momento = excel.a_local(
                att.check_in if clave == 'entrada' else att.check_out,
                contexto['tz'])
            sheet.write(fila, col,
                        momento.strftime('%H:%M') if momento else '—',
                        fmt['centro'][banda])

        elif tipo == 'horas':
            valor = {
                'wh': att.worked_hours, 'ot': att.overtime,
                'hh': att.holiday_hours, 'late': att.hours_late,
            }[clave] or 0.0

            # En blanco y no en cero: la columna se lee de un vistazo y un
            # cero en cada día que no hizo extras la ensucia.
            if valor:
                sheet.write_number(fila, col, excel.horas_a_excel(valor),
                                   fmt['horas'][banda])
            else:
                sheet.write_blank(fila, col, None, fmt['horas'][banda])

    def _write_total(self, sheet, fila, columnas, personas, dias, totales, fmt):
        """El total general, al pie.

        Abajo y no arriba: es lo que se controla contra la planilla de pago,
        y con la gente ordenada por nombre queda al lado de la última fila
        que se leyó.
        """
        sheet.write(fila, 0, 'TOTAL     ·     %s     ·     %s' % (
            self._plural(personas, 'persona', 'personas'),
            self._plural(dias, 'día trabajado', 'días trabajados'),
        ), fmt['total'])
        sheet.set_row(fila, 22)

        for col, (_et, clave, tipo, _an) in enumerate(columnas):
            if col == 0:
                continue

            if tipo == 'horas':
                sheet.write_number(fila, col,
                                   excel.horas_a_excel(totales[clave]),
                                   fmt['total_horas'])
            else:
                sheet.write_blank(fila, col, None, fmt['total'])

    def _etiqueta_dia(self, attendance):
        return dict(attendance._fields['day_of_week'].selection).get(
            attendance.day_of_week, '') or '—'

    def _plural(self, cantidad, singular, plural):
        return '%s %s' % (cantidad, singular if cantidad == 1 else plural)

    # ==================================================================
    # ACCIONES
    # ==================================================================
    def _nombre_archivo(self):
        desde, hasta = self._rango()

        if self.period_mode == 'extra':
            return 'horas_extra_fijos_%s_a_%s.xlsx' % (
                desde.strftime('%Y%m%d'), hasta.strftime('%Y%m%d'))

        return 'quincena_eventuales_%s_%sq.xlsx' % (
            desde.strftime('%Y%m'), self.quincena)

    def action_generar_excel(self):
        self.ensure_one()

        attendances = self._fetch_attendances()

        # Un archivo vacío es peor que un error: se baja, se abre, no tiene
        # filas y nadie sabe si es que no trabajaron o si el filtro estaba
        # mal puesto.
        if not attendances:
            raise UserError(
                'No hay asistencias en ese período con los filtros elegidos.\n\n'
                '%s\n\nRevisá el establecimiento y el turno: son los dos que '
                'más seguido dejan el reporte sin datos.' % self._linea_periodo())

        contenido = self._build_workbook(attendances)

        adjunto = self.env['ir.attachment'].create({
            'name': self._nombre_archivo(),
            'type': 'binary',
            'datas': base64.b64encode(contenido),
            'store_fname': self._nombre_archivo(),
            'mimetype': 'application/vnd.openxmlformats-officedocument.'
                        'spreadsheetml.sheet',
        })

        _logger.info('Reporte de liquidación (%s): %s marcas, %s.',
                     self.period_mode, len(attendances), self._linea_periodo())

        return {
            'type': 'ir.actions.act_url',
            'url': '/web/content/%s?download=true' % adjunto.id,
            'target': 'self',
        }
