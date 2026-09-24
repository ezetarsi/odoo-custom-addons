# -*- coding: utf-8 -*-
"""Reportes para liquidar: quincena de eventuales y horas extra de fijos.

Dos entradas de menú y un solo motor. Lo único que cambia entre ellos es el
período -la quincena del calendario contra el mes de liquidación, que va del
21 al 20- y a quién alcanzan. Los filtros, las cuentas y el armado del Excel
son los mismos, y tenerlos dos veces significaría arreglar cada cosa dos
veces.

Es otro reporte que el de `hr_report_attendance_wizard`: aquel mide
comportamiento -llegadas tarde, ausencias injustificadas, gráficos por área-
y este sirve para pagar. Por eso acá el detalle es una tabla plana, como la
lista de asistencias, y lo que importa son los totales por persona.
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
    # de él salen el período, el tipo de empleado y los títulos.
    period_mode = fields.Selection(
        selection=[
            ('quincena', 'Quincena de eventuales'),
            ('extra', 'Horas extra de fijos'),
        ],
        string='Reporte',
        default='quincena',
        required=True,
    )

    # El año no se elige: siempre es el que corre.
    #
    # Liquidar es una tarea del mes en curso, y dejarlo elegible solo abría
    # la puerta a sacar sin querer el reporte de un año que ya se pagó. Se
    # muestra igual, en vez de esconderlo, para que quede claro sobre qué
    # año salió el archivo.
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
            return 'Horas extra · Personal fijo'

        return 'Quincena · Eventuales'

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

        return '  ·  '.join(partes)

    def _formatos(self, workbook):
        """Formatos del Excel, con la paleta del módulo.

        Las horas se guardan como fracción de día y se muestran con
        `[h]:mm:ss`: quedan como números, así que se pueden sumar en la
        planilla. Escritas como texto, cualquier control que quiera hacer
        RRHH sobre el archivo daría cero.
        """
        banda = {'bg_color': excel.GRIS_BANDA}

        def celda(extra=None, gris=False):
            base = {'border': 1, 'border_color': excel.BORDE,
                    'valign': 'vcenter', 'font_size': 10}
            base.update(banda if gris else {})
            base.update(extra or {})

            return workbook.add_format(base)

        return {
            'titulo': workbook.add_format({
                'bold': True, 'font_size': 15, 'font_color': excel.PURPURA}),
            'periodo': workbook.add_format({
                'font_size': 10, 'font_color': '#666666'}),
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
            'entero': [celda({'align': 'center'}),
                       celda({'align': 'center'}, gris=True)],
            'total': workbook.add_format({
                'bold': True, 'font_size': 10, 'bg_color': excel.PURPURA_SUAVE,
                'border': 1, 'border_color': excel.BORDE,
                'valign': 'vcenter'}),
            'total_horas': workbook.add_format({
                'bold': True, 'font_size': 10, 'bg_color': excel.PURPURA_SUAVE,
                'border': 1, 'border_color': excel.BORDE, 'align': 'right',
                'num_format': excel.FORMATO_HORAS}),
            'total_entero': workbook.add_format({
                'bold': True, 'font_size': 10, 'bg_color': excel.PURPURA_SUAVE,
                'border': 1, 'border_color': excel.BORDE, 'align': 'center'}),
        }

    def _columnas_resumen(self):
        """Columnas de la hoja de resumen, que es la que se usa para pagar.

        Las horas trabajadas no van en el reporte de horas extra: ahí lo que
        se liquida son las extras, y tener al lado el total de la jornada
        normal se presta a sumar de más. En la quincena del eventual sí van,
        porque es justamente lo que se le paga.

        En el detalle quedan siempre: ahí no se suma nada, se controla el
        día contra la marca.
        """
        columnas = [
            ('EMPLEADO', 'name', 'texto', 34),
            ('DÍAS TRAB.', 'dias', 'entero', 11),
        ]

        if self.period_mode != 'extra':
            columnas.append(('HS. TRABAJADAS', 'wh', 'horas', 15))

        return columnas + [
            ('HS. AL 50%', 'ot', 'horas', 13),
            ('HS. AL 100%', 'hh', 'horas', 13),
            ('TOTAL EXTRA', 'extra', 'horas', 13),
            ('HS. RETRASO', 'late', 'horas', 13),
        ]

    # Hoja de detalle: una fila por marca, las mismas columnas que la lista
    # de asistencias.
    COLUMNAS_DETALLE = (
        ('EMPLEADO', 34), ('FECHA', 11), ('DÍA', 11), ('ENTRADA', 9),
        ('SALIDA', 9), ('HS. TRABAJADAS', 15), ('HS. AL 50%', 13),
        ('HS. AL 100%', 13), ('HS. RETRASO', 13), ('TIPO DE INGRESO', 16),
        ('ESTABLECIMIENTO', 18), ('TURNO', 12),
        # Ancha de verdad: acá caen la justificación del lector -que son
        # frases largas- y el motivo de la licencia o del permiso.
        ('MOTIVO / JUSTIFICACIÓN', 80),
    )

    def _build_workbook(self, attendances):
        """Devuelve el xlsx en bytes."""
        self.ensure_one()

        salida = io.BytesIO()
        workbook = xlsxwriter.Workbook(salida, {'in_memory': True})

        por_empleado = self._totales(attendances)

        self._write_resumen(workbook, por_empleado)
        self._write_detalle(workbook, por_empleado)

        workbook.close()
        salida.seek(0)

        return salida.read()

    def _write_resumen(self, workbook, por_empleado):
        sheet = workbook.add_worksheet('Resumen')
        fmt = self._formatos(workbook)
        columnas = self._columnas_resumen()

        sheet.write(0, 0, self._titulo(), fmt['titulo'])
        sheet.write(1, 0, self._linea_periodo(), fmt['periodo'])

        fila_cab = 3

        for col, (etiqueta, _clave, _tipo, ancho) in enumerate(columnas):
            sheet.set_column(col, col, ancho)
            sheet.write(fila_cab, col, etiqueta, fmt['cab'])

        fila = fila_cab + 1
        totales = {'dias': 0, 'wh': 0.0, 'ot': 0.0, 'hh': 0.0,
                   'extra': 0.0, 'late': 0.0}

        for i, datos in enumerate(por_empleado):
            banda = i % 2
            valores = self._valores_resumen(datos)

            for col, (_etiqueta, clave, tipo, _ancho) in enumerate(columnas):
                valor = valores[clave]

                if tipo == 'horas':
                    sheet.write_number(fila, col, excel.horas_a_excel(valor),
                                       fmt['horas'][banda])
                elif tipo == 'entero':
                    sheet.write_number(fila, col, valor, fmt['entero'][banda])
                else:
                    sheet.write(fila, col, valor, fmt['texto'][banda])

                if clave in totales:
                    totales[clave] += valor

            fila += 1

        # El total va abajo y no arriba: es lo que se controla contra la
        # planilla de pago, y con la gente ordenada por nombre queda al lado
        # de la última fila que se leyó.
        sheet.write(fila, 0, 'TOTAL (%s)' % self._plural(
            len(por_empleado), 'persona', 'personas'), fmt['total'])

        for col, (_etiqueta, clave, tipo, _ancho) in enumerate(columnas):
            if clave == 'name':
                continue

            if tipo == 'horas':
                sheet.write_number(fila, col,
                                   excel.horas_a_excel(totales[clave]),
                                   fmt['total_horas'])
            else:
                sheet.write_number(fila, col, totales[clave],
                                   fmt['total_entero'])

        sheet.freeze_panes(fila_cab + 1, 0)
        sheet.autofilter(fila_cab, 0, fila - 1, len(columnas) - 1)

    def _valores_resumen(self, datos):
        return {
            'name': datos['name'],
            'dias': len(datos['dias']),
            'wh': datos['wh'],
            'ot': datos['ot'],
            'hh': datos['hh'],
            'extra': datos['ot'] + datos['hh'],
            'late': datos['late'],
        }

    def _write_detalle(self, workbook, por_empleado):
        """Una fila por marca, con el nombre repetido en cada una.

        Repetido y no agrupado como en la pantalla de Odoo a propósito: así
        la hoja es una tabla de verdad, con filtro y tabla dinámica. Los
        totales por persona ya están en la otra hoja.
        """
        sheet = workbook.add_worksheet('Detalle')
        fmt = self._formatos(workbook)
        tz = excel.zona_horaria(self.env)

        estados = dict(
            self.env['hr.attendance']._fields['type_income'].selection)
        turnos = dict(
            self.env['hr.attendance']._fields['employee_type_shift'].selection)

        sheet.write(0, 0, '%s · detalle por día' % self._titulo(),
                    fmt['titulo'])
        sheet.write(1, 0, self._linea_periodo(), fmt['periodo'])

        fila_cab = 3

        for col, (etiqueta, ancho) in enumerate(self.COLUMNAS_DETALLE):
            sheet.set_column(col, col, ancho)
            sheet.write(fila_cab, col, etiqueta, fmt['cab'])

        fila = fila_cab + 1

        for datos in por_empleado:
            for att in datos['marcas']:
                banda = fila % 2
                entrada = excel.a_local(att.check_in, tz)
                salida = excel.a_local(att.check_out, tz)

                sheet.write(fila, 0, datos['name'], fmt['texto'][banda])

                if att.check_in_date:
                    sheet.write_datetime(fila, 1, att.check_in_date,
                                         fmt['fecha'][banda])
                else:
                    sheet.write_blank(fila, 1, None, fmt['texto'][banda])

                sheet.write(fila, 2, self._etiqueta_dia(att),
                            fmt['centro'][banda])
                sheet.write(fila, 3,
                            entrada.strftime('%H:%M') if entrada else '—',
                            fmt['centro'][banda])
                sheet.write(fila, 4,
                            salida.strftime('%H:%M') if salida else '—',
                            fmt['centro'][banda])

                for col, valor in ((5, att.worked_hours), (6, att.overtime),
                                   (7, att.holiday_hours), (8, att.hours_late)):
                    sheet.write_number(fila, col,
                                       excel.horas_a_excel(valor or 0.0),
                                       fmt['horas'][banda])

                sheet.write(fila, 9, estados.get(att.type_income, ''),
                            fmt['centro'][banda])
                sheet.write(fila, 10, att.work_site_id.name or '',
                            fmt['texto'][banda])
                sheet.write(fila, 11,
                            turnos.get(att.employee_type_shift, ''),
                            fmt['centro'][banda])
                sheet.write(fila, 12, self._motivo(att), fmt['texto'][banda])
                fila += 1

        sheet.freeze_panes(fila_cab + 1, 0)

        if fila > fila_cab + 1:
            sheet.autofilter(fila_cab, 0, fila - 1,
                             len(self.COLUMNAS_DETALLE) - 1)

    def _motivo(self, attendance):
        """Por qué ese día no fue normal.

        El motivo de la licencia o del permiso manda sobre la justificación
        escrita a mano: es el dato cargado en el sistema, no una nota.
        """
        return (attendance.absence_reason
                or (attendance.justification or '').strip() or '')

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
