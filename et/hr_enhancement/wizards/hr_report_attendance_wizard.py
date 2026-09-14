"""Reporte de asistencias en Excel: descarga manual y envío semanal.

El mismo armado sirve para las dos puntas. El cron no duplica nada: crea un
registro del asistente con el rango de la semana pasada y llama a los mismos
métodos que usa el botón, así lo que se manda por correo es exactamente lo
que se ve al descargarlo a mano.
"""

import base64
import io
import logging
import unicodedata

from datetime import datetime, timedelta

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

    # Áreas que se informan como una sola.
    #
    # El reporte agrupa por NOMBRE y no por id -así dos áreas homónimas ya
    # caían juntas-, así que unificar es mapear nombres. La clave va en
    # minúsculas y sin acentos para que no dependa de cómo se haya tipeado
    # el área en la ficha.
    #
    # Ojo: si alguien renombra el área en Odoo, deja de entrar acá y vuelve
    # a informarse por separado. La alternativa sería un `parent_id` en
    # hr.work.area, que es más trabajo y toca el modelo.
    AREA_ALIAS = {
        'administracion': 'Administración y Finanzas',
        'finanzas': 'Administración y Finanzas',
        'administracion y finanzas': 'Administración y Finanzas',
    }

    # Las seis métricas que se cuentan por empleado y por área, en el orden
    # en el que salen en el Excel. La lista vive acá porque la usan el
    # acumulador, las dos hojas y los totales: repetirla en cada lugar era
    # la forma segura de que alguna quedara desfasada.
    # La salida anticipada va última: es lo único que mira el final de la
    # jornada, y en el medio cortaba la lectura de las que miran el
    # principio -llegó, llegó en hora, llegó tarde- y las que miran si vino.
    METRICAS = (
        ('dias', 'DÍAS TRAB.'),
        ('a_tiempo', 'A TIEMPO'),
        ('tarde', 'TARDE'),
        ('aus_just', 'AUS. JUST.'),
        ('aus_injust', 'AUS. INJUST.'),
        ('anticipadas', 'SAL. ANTIC.'),
    )

    def _col_detalle(self, con_horas):
        """Dónde cae cada columna del detalle desplegable.

        Sin las tres de horas, todo lo que venía a la derecha se corre. Va
        en un solo lugar porque el detalle lo escriben cuatro bloques —la
        cabecera y las filas de área, empleado y marca—: con los números
        repetidos en cada uno, sacar una columna dejaba huecos en tres.
        """
        columnas = {'jerarquia': 0, 'fecha': 1, 'entrada': 2, 'salida': 3}
        siguiente = 4

        if con_horas:
            columnas['wh'] = siguiente
            columnas['ot'] = siguiente + 1
            columnas['hh'] = siguiente + 2
            siguiente += 3

        for nombre in ('estado', 'tipo', 'turno', 'sede'):
            columnas[nombre] = siguiente
            siguiente += 1

        return columnas

    def _muestra_horas(self):
        """Si el reporte lleva columnas de horas.

        En el de fijos no. El fijo cobra un básico, no por hora: lo que se
        mira de él es si trabajó el día o no, y a qué hora llegó. Las horas
        trabajadas, las del 50% y las del 100% eran tres columnas en cero
        —o irrelevantes— entre las que sí se leen.

        El eventual es al revés: cobra por hora y el recargo es parte de la
        liquidación, así que ahí las columnas se quedan. En el reporte
        cruzado también, porque incluye eventuales.
        """
        return self.employee_type != 'employee'

    def _columnas_area(self):
        """Las columnas del resumen por área, en orden.

        No son las mismas que las de la hoja por persona. Ahí "5 días
        trabajados" se entiende solo; acá el total del área son jornadas
        sumadas entre toda su gente, y "30 días trabajados" en un área de
        cinco personas no se lee como nada. Por eso el área muestra además
        el promedio por persona y el porcentaje de puntualidad, que son
        las dos cifras que sí se pueden comparar entre un área de diez y
        una de uno.

        Cada entrada es (etiqueta, clave, tipo). El tipo decide el formato
        y cómo se calcula la fila de total: los promedios y porcentajes se
        rehacen desde los totales, sumarlos daría cualquier cosa.
        """
        con_horas = self._muestra_horas()

        columnas = [
            ('ÁREA', 'area', 'texto'),
            ('EMPLEADOS', 'empleados', 'entero'),
        ]

        if con_horas:
            columnas.append(('MARCAS', 'marcas', 'entero'))

        columnas += [
            # El denominador del porcentaje, a la vista. Repite el mismo
            # número en todas las filas a propósito: sin él, "89%" obliga
            # a ir a buscar al subtítulo contra cuántos días se calculó.
            # Con las tres juntas la fila se lee sola: 7 personas por 5
            # días es lo esperado, y de eso vino el 89%.
            ('DÍAS LABORALES', 'dias_periodo', 'entero'),
            ('% ASISTENCIA', 'pct_asistencia', 'porcentaje'),
            ('% A TIEMPO', 'pct_a_tiempo', 'porcentaje'),
            ('TARDE', 'tarde', 'entero'),
            ('AUS. JUST.', 'aus_just', 'entero'),
            ('AUS. INJUST.', 'aus_injust', 'entero'),
            ('SAL. ANTIC.', 'anticipadas', 'entero'),
        ]

        if con_horas:
            columnas += [
                ('H. TRABAJADAS', 'wh', 'horas'),
                ('H. 50%', 'ot', 'horas'),
                ('H. 100%', 'hh', 'horas'),
            ]

        return columnas

    def _col_area(self, clave):
        """Columna de un dato en la tabla de totales por área.

        Los gráficos apuntan a rangos de celdas, así que se resuelve desde
        el mismo plan que dibuja la tabla: si una columna se corre y el
        gráfico no, la serie queda leyendo otra sin dar ningún error.
        """
        for i, (_etiqueta, nombre, _tipo) in enumerate(self._columnas_area()):
            if nombre == clave:
                return i

        raise ValueError('Columna desconocida: %s' % clave)

    def _area_label(self, employee):
        """El área con la que se informa al empleado.

        Se normaliza a minúsculas y sin acentos antes de buscar el alias:
        "Administración", "administracion" y "ADMINISTRACION" son la misma
        área cargada tres veces distinto.
        """
        nombre = (employee.work_area_id.name or '').strip()

        if not nombre:
            return self.SIN_AREA

        plano = ''.join(
            c for c in unicodedata.normalize('NFD', nombre.lower())
            if unicodedata.category(c) != 'Mn'
        )

        return self.AREA_ALIAS.get(plano, nombre)

    def _late_justified_days(self, attendances):
        """Días con la llegada tarde o la salida anticipada autorizadas.

        Devuelve dos conjuntos de (empleado, día). Se consulta hr.absence
        UNA vez para todo el período en vez de leer `late_justified` marca
        por marca: ese campo es calculado y no almacenado, así que cada
        lectura dispara su propia búsqueda.
        """
        dias = [a.check_in_date for a in attendances if a.check_in_date]

        if not dias:
            return set(), set()

        permisos = self.env['hr.absence'].sudo().search([
            ('employee_id', 'in', attendances.mapped('employee_id').ids),
            ('date', '>=', min(dias)),
            ('date', '<=', max(dias)),
            ('absence_type', 'in', ('late', 'early_leave')),
        ])

        tarde, salida = set(), set()

        for permiso in permisos:
            clave = (permiso.employee_id.id, permiso.date)

            if permiso.absence_type == 'late':
                tarde.add(clave)
            else:
                salida.add(clave)

        return tarde, salida

    def _totales(self, attendances):
        """Totales por empleado y por día, que alimentan hojas y gráficos.

        Las seis métricas se cuentan por DÍA y no por marca. Un empleado con
        turno partido -o con una corrección cargada a mano- tiene dos marcas
        el mismo día, y contarlas por marca le sumaba dos días trabajados y
        dos llegadas a tiempo. Contadas por día, la cuenta cierra sola:
        días trabajados = a tiempo + tarde.
        """
        ausencias = self.env['hr.attendance'].ABSENCE_INCOME_TYPES
        permisos_tarde, permisos_salida = self._late_justified_days(attendances)

        por_empleado = {}
        por_dia = {}

        for att in attendances:
            emp = att.employee_id

            acumulado = por_empleado.setdefault(emp.id, {
                'id': emp.id,
                'name': emp.name or '—',
                'area': self._area_label(emp),
                'tipo': self.TIPO_LABELS.get(emp.employee_type, ''),
                'turno': dict(emp._fields['type_shift'].selection).get(
                    emp.type_shift, ''),
                # Los eventuales no tienen establecimiento cargado en la
                # ficha, pero fichan siempre en Depósito.
                'sede': emp.work_site_id.name or (
                    'Depósito' if emp.employee_type == 'eventual' else ''),
                'wh': 0.0, 'ot': 0.0, 'hh': 0.0, 'marcas': 0,
                # Conjuntos de días mientras se acumula; se convierten a
                # números al final.
                '_dias': set(), '_tarde': set(), '_anticipadas': set(),
                '_falta': set(), '_just': set(),
            })
            acumulado['wh'] += att.worked_hours or 0.0
            acumulado['ot'] += att.overtime or 0.0
            acumulado['hh'] += att.holiday_hours or 0.0
            acumulado['marcas'] += 1

            dia_local = att.check_in_date

            if dia_local:
                clave = (emp.id, dia_local)

                if att.type_income == 'F':
                    acumulado['_falta'].add(dia_local)
                elif att.type_income in ausencias:
                    acumulado['_just'].add(dia_local)
                else:
                    # Marca real: cuenta como jornada.
                    acumulado['_dias'].add(dia_local)

                    # Una llegada tarde autorizada no es una llegada tarde:
                    # el permiso justifica, no borra el 'PT'.
                    if (att.type_income == 'PT'
                            and clave not in permisos_tarde):
                        acumulado['_tarde'].add(dia_local)

                    if att.early_leave and clave not in permisos_salida:
                        acumulado['_anticipadas'].add(dia_local)

            if dia_local:
                dia = por_dia.setdefault(dia_local, {
                    'wh': 0.0, 'ot': 0.0, 'hh': 0.0, 'marcas': 0,
                    # Gente, no marcas: el turno partido no cuenta doble.
                    '_dias': set(), '_tarde': set(), '_anticipadas': set(),
                    '_falta': set(), '_just': set(),
                })
                dia['wh'] += att.worked_hours or 0.0
                dia['ot'] += att.overtime or 0.0
                dia['hh'] += att.holiday_hours or 0.0
                dia['marcas'] += 1

                if att.type_income == 'F':
                    dia['_falta'].add(emp.id)
                elif att.type_income in ausencias:
                    dia['_just'].add(emp.id)
                else:
                    dia['_dias'].add(emp.id)

                    if (att.type_income == 'PT'
                            and (emp.id, dia_local) not in permisos_tarde):
                        dia['_tarde'].add(emp.id)

                    if (att.early_leave
                            and (emp.id, dia_local) not in permisos_salida):
                        dia['_anticipadas'].add(emp.id)

        for acumulado in por_empleado.values():
            self._cerrar_metricas(acumulado)

        for acumulado in por_dia.values():
            self._cerrar_metricas(acumulado)

        return por_empleado, por_dia

    def _cerrar_metricas(self, acumulado):
        """Pasa los conjuntos de días a los seis números finales.

        Las ausencias se restan de los días con marca real: una falta
        cargada a mano puede convivir con la marca del mismo día -el
        registro automático solo borra las que generó él-, y en ese caso
        manda la marca, que es el hecho.
        """
        dias = acumulado.pop('_dias')
        tarde = acumulado.pop('_tarde')
        anticipadas = acumulado.pop('_anticipadas')
        falta = acumulado.pop('_falta')
        just = acumulado.pop('_just')

        acumulado['dias'] = len(dias)
        acumulado['tarde'] = len(tarde)
        acumulado['a_tiempo'] = len(dias - tarde)
        acumulado['anticipadas'] = len(anticipadas)
        acumulado['aus_injust'] = len(falta - dias)
        acumulado['aus_just'] = len(just - dias)

    def _build_workbook(self, attendances):
        """Devuelve el xlsx en bytes."""
        self.ensure_one()

        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output, {'in_memory': True})

        por_empleado, por_dia = self._totales(attendances)

        # Los dias con marcas se cuentan una vez y viajan a las tres
        # hojas: es la referencia contra la que se lee el promedio por
        # persona, y calcularlo en cada una abria la puerta a que una
        # dijera ocho y otra nueve.
        n_dias = len(por_dia)

        self._write_summary_sheet(workbook, por_empleado, por_dia)
        self._write_person_sheet(workbook, por_empleado, n_dias)
        self._write_area_sheet(
            workbook, attendances, por_empleado, n_dias)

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
            # Las métricas van en el mismo púrpura que ÁREA y EMPLEADOS:
            # son todas columnas de la misma tabla y pintarlas distinto
            # sugería una separación que no existe. El turquesa, el naranja
            # y el rosa quedan reservados para las tres de horas, donde el
            # color sí significa algo: es el de su serie en el gráfico.
            'cab_metrica': cabecera(excel.PURPURA),
            # La hora de entrada y de salida, marcadas cuando hubo
            # tardanza o salida anticipada.
            'hora_tarde': [
                celda(align='right', bold=True, font_color='#8f3a00',
                      bg_color=excel.NARANJA_SUAVE),
                celda(excel.NARANJA_SUAVE, align='right', bold=True,
                      font_color='#8f3a00')],
            'hora_anticipada': [
                celda(align='right', bold=True, font_color='#8c2f5a',
                      bg_color=excel.ROSA_SUAVE),
                celda(excel.ROSA_SUAVE, align='right', bold=True,
                      font_color='#8c2f5a')],
            # Tarjetas del tablero: rótulo chico arriba, número grande
            # abajo. Es lo primero que se ve al abrir el archivo.
            'kpi_label': workbook.add_format({
                'bold': True, 'font_size': 9, 'font_color': '#FFFFFF',
                'bg_color': excel.PURPURA, 'align': 'center',
                'valign': 'vcenter', 'text_wrap': True,
                'border': 1, 'border_color': excel.BORDE,
            }),
            'kpi_valor': workbook.add_format({
                'bold': True, 'font_size': 22, 'font_color': excel.PURPURA,
                'bg_color': '#FFFFFF', 'align': 'center', 'valign': 'vcenter',
                'num_format': '0', 'border': 1, 'border_color': excel.BORDE,
            }),
            'kpi_valor_alerta': workbook.add_format({
                'bold': True, 'font_size': 22, 'font_color': '#8f3a00',
                'bg_color': excel.NARANJA_SUAVE, 'align': 'center',
                'valign': 'vcenter', 'num_format': '0',
                'border': 1, 'border_color': excel.BORDE,
            }),
            'kpi_valor_pct': workbook.add_format({
                'bold': True, 'font_size': 22, 'font_color': '#0b6b69',
                'bg_color': excel.TURQUESA_SUAVE, 'align': 'center',
                'valign': 'vcenter', 'num_format': '0%',
                'border': 1, 'border_color': excel.BORDE,
            }),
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
            # Promedios: un decimal alcanza. "5,8 días" se lee; "5,8333" no.
            'decimal': [celda(num_format='0.0', align='right'),
                        celda(excel.GRIS_BANDA, num_format='0.0',
                              align='right')],
            'porcentaje': [celda(num_format='0%', align='right'),
                           celda(excel.GRIS_BANDA, num_format='0%',
                                 align='right')],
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
            'total_decimal': celda(excel.PURPURA_SUAVE, bold=True, align='right',
                                   num_format='0.0', font_color=excel.PURPURA),
            'total_porcentaje': celda(excel.PURPURA_SUAVE, bold=True,
                                      align='right', num_format='0%',
                                      font_color=excel.PURPURA),
            'vacio': celda(align='center', italic=True, font_color='#888888'),
        }

    def _write_summary_sheet(self, workbook, por_empleado, por_dia):
        """Tablero: los totales del periodo arriba, el dia a dia abajo.

        Arranca con seis tarjetas grandes porque es lo que se mira primero
        al abrir el archivo -cuantos dias se trabajaron, cuantas llegadas
        tarde hubo-, y recien despues el detalle por dia.

        Las columnas de horas solo salen cuando el reporte las tiene: en el
        de fijos no existen.
        """
        con_horas = self._muestra_horas()
        n_dias = len(por_dia)

        sheet = workbook.add_worksheet('Resumen')
        sheet.hide_gridlines(2)

        # Doce columnas: seis tarjetas de dos columnas cada una.
        ultima = 11

        sheet.set_column(0, 0, 26)
        sheet.set_column(1, ultima, 15)
        sheet.set_row(0, 34)
        sheet.set_row(1, 26)

        fmt = self._formatos_resumen(workbook)

        sheet.merge_range(0, 0, 0, ultima, 'SEBIGUS SRL', fmt['titulo'])
        sheet.merge_range(
            1, 0, 1, ultima, 'RESUMEN DE ASISTENCIAS', fmt['subtitulo'])
        sheet.merge_range(
            2, 0, 2, ultima,
            self._linea_rango(n_dias),
            fmt['rango'])

        empleados = sorted(por_empleado.values(), key=lambda d: d['name'])
        dias = sorted(por_dia.items())

        if not empleados and not dias:
            sheet.merge_range(
                4, 0, 4, ultima,
                'No hay asistencias en el rango y el alcance elegidos.',
                fmt['vacio'])
            return

        fila_cab = self._write_kpi_strip(sheet, fmt, empleados, dias, ultima)

        # ---------------- Detalle por dia ----------------
        columnas = [('FECHA', 'fecha')]

        for clave, etiqueta in self.METRICAS:
            # En el dia a dia "DIAS TRAB." no dice nada: lo que se cuenta
            # es cuanta gente vino ese dia.
            columnas.append(
                ('PRESENTES' if clave == 'dias' else etiqueta, clave))

        if con_horas:
            columnas += [('H. TRABAJADAS', 'wh'), ('H. 50%', 'ot'),
                         ('H. 100%', 'hh'), ('MARCAS', 'marcas')]

        estilos_cab = {'wh': 'cab_wh', 'ot': 'cab_ot', 'hh': 'cab_hh'}
        estilos_total = {'wh': 'total_wh', 'ot': 'total_ot', 'hh': 'total_hh'}

        for col, (etiqueta, clave) in enumerate(columnas):
            estilo = estilos_cab.get(
                clave, 'cab_texto' if clave == 'fecha' else 'cab_metrica')
            sheet.write(fila_cab, col, etiqueta, fmt[estilo])

        sheet.set_row(fila_cab, 32)

        for i, (dia, datos) in enumerate(dias):
            fila = fila_cab + 1 + i
            banda = i % 2

            sheet.write_datetime(fila, 0, dia, fmt['fecha'][banda])

            for col, (_etiqueta, clave) in enumerate(columnas[1:], start=1):
                if clave in estilos_total:
                    sheet.write_number(
                        fila, col, excel.horas_a_excel(datos[clave]),
                        fmt['horas'][banda])
                else:
                    sheet.write_number(
                        fila, col, datos[clave], fmt['entero'][banda])

        fila_total = fila_cab + 1 + len(dias)
        sheet.write(fila_total, 0, 'TOTAL (%s)'
                    % self._plural(len(dias), 'día', 'días'),
                    fmt['total_texto'])

        for col, (_etiqueta, clave) in enumerate(columnas[1:], start=1):
            if clave in estilos_total:
                sheet.write_number(
                    fila_total, col,
                    excel.horas_a_excel(sum(d[clave] for _f, d in dias)),
                    fmt[estilos_total[clave]])
            else:
                sheet.write_number(
                    fila_total, col, sum(d[clave] for _f, d in dias),
                    fmt['total_entero'])

        # Solo las filas: congelar además la columna A dibuja una línea
        # vertical entre A y B que parte la hoja al medio, y acá no hace
        # falta porque la tabla entra entera en pantalla.
        sheet.freeze_panes(fila_cab + 1, 0)
        sheet.autofilter(fila_cab, 0, fila_total - 1, len(columnas) - 1)

        self._insert_day_chart(
            workbook, sheet, fila_cab, len(dias), columnas, con_horas)

    def _write_kpi_strip(self, sheet, fmt, empleados, dias, ultima):
        """Las seis tarjetas del tablero. Devuelve la fila de la tabla.

        Ninguna muestra jornadas sumadas. El total de jornadas del período
        —237 en una semana de cincuenta personas— no se lee: quien mira el
        resumen espera ver cuántos días abarca y cuánta gente hubo, no el
        producto de los dos. Las jornadas siguen estando, por persona y por
        área, que es donde significan algo.

        Las tres últimas son las que piden atención, así que se pintan
        cuando no son cero.
        """
        fila_label = 4
        fila_valor = 5

        sheet.set_row(fila_label, 24)
        sheet.set_row(fila_valor, 44)

        jornadas = sum(d['dias'] for d in empleados)
        a_tiempo = sum(d['a_tiempo'] for d in empleados)

        tarjetas = [
            ('DÍAS LABORALES', len(dias), 'kpi_valor'),
            ('PERSONAS', len(empleados), 'kpi_valor'),
            ('PUNTUALIDAD',
             (a_tiempo / jornadas) if jornadas else 0.0, 'kpi_valor_pct'),
            ('LLEGADAS TARDE',
             sum(d['tarde'] for d in empleados), 'alerta'),
            ('SALIDAS ANTICIPADAS',
             sum(d['anticipadas'] for d in empleados), 'alerta'),
            ('AUSENCIAS INJUSTIFICADAS',
             sum(d['aus_injust'] for d in empleados), 'alerta'),
        ]

        for i, (etiqueta, valor, estilo) in enumerate(tarjetas):
            desde = i * 2
            hasta = desde + 1

            if hasta > ultima:
                break

            if estilo == 'alerta':
                estilo = 'kpi_valor_alerta' if valor else 'kpi_valor'

            sheet.merge_range(
                fila_label, desde, fila_label, hasta, etiqueta,
                fmt['kpi_label'])
            sheet.merge_range(
                fila_valor, desde, fila_valor, hasta, valor, fmt[estilo])

        return fila_valor + 2

    def _insert_day_chart(self, workbook, sheet, fila_cab, n_dias, columnas,
                          con_horas):
        """El dia a dia, en el grafico que corresponda al tipo de reporte.

        En fijos son personas por dia -a tiempo, tarde y salidas
        anticipadas-, porque no hay horas que graficar. En eventuales se
        mantienen las horas, que es lo que se liquida.
        """
        if not n_dias:
            return

        indices = {clave: col for col, (_e, clave) in enumerate(columnas)}
        primera = fila_cab + 1
        final = fila_cab + n_dias

        chart = workbook.add_chart({'type': 'column', 'subtype': 'stacked'})

        if con_horas:
            series = (('H. Trabajadas', 'wh', excel.TURQUESA),
                      ('H. 50%', 'ot', excel.NARANJA),
                      ('H. 100%', 'hh', excel.ROSA))
            titulo = 'Horas por día'
            eje = {'name': 'Horas', 'num_format': '[h]:mm'}
        else:
            series = (('A tiempo', 'a_tiempo', excel.TURQUESA),
                      ('Tarde', 'tarde', excel.NARANJA),
                      ('Salidas anticipadas', 'anticipadas', excel.ROSA))
            titulo = 'Asistencia por día'
            eje = {'name': 'Personas', 'num_format': '0',
                   'major_gridlines': {'visible': True}}

        for nombre, clave, color in series:
            col = indices[clave]
            chart.add_series({
                'name': nombre,
                'categories': ['Resumen', primera, 0, final, 0],
                'values': ['Resumen', primera, col, final, col],
                'fill': {'color': color},
                'border': {'none': True},
            })

        chart.set_title({
            'name': titulo,
            'name_font': {'color': excel.PURPURA, 'size': 14, 'bold': True},
        })
        chart.set_y_axis(eje)
        chart.set_x_axis({'num_format': 'dd/mm'})
        chart.set_legend({'position': 'bottom'})
        chart.set_chartarea({'border': {'none': True}})
        chart.set_size({'width': 1200, 'height': 480})

        sheet.insert_chart(fila_cab + n_dias + 4, 0, chart)

    def _write_person_sheet(self, workbook, por_empleado, n_dias):
        """Una fila por persona con las seis métricas de asistencia.

        No lleva las columnas de horas al 50% y al 100%: esta hoja mide
        presencia y puntualidad, no lo que se paga. Las horas extra siguen
        estando en Resumen y en el detalle de Por Área, que es donde se
        miran para liquidar.

        Los números van por DÍA, no por marca, así que la cuenta cierra:
        días trabajados = a tiempo + tarde.
        """
        con_horas = self._muestra_horas()

        sheet = workbook.add_worksheet('Por Persona')
        sheet.hide_gridlines(2)
        sheet.set_column(0, 0, 36)
        sheet.set_column(1, 1, 28)
        sheet.set_column(2, 7, 14)
        sheet.set_column(8, 8, 16)
        sheet.set_row(0, 34)
        sheet.set_row(1, 26)

        fmt = self._formatos_resumen(workbook)
        ultima = 8 if con_horas else 7

        sheet.merge_range(0, 0, 0, ultima, 'SEBIGUS SRL', fmt['titulo'])
        sheet.merge_range(
            1, 0, 1, ultima, 'ASISTENCIA POR PERSONA', fmt['subtitulo'])
        sheet.merge_range(
            2, 0, 2, ultima,
            self._linea_rango(n_dias),
            fmt['rango'])

        fila_cab = 4
        empleados = sorted(por_empleado.values(), key=lambda d: d['name'])

        if not empleados:
            sheet.merge_range(
                fila_cab, 0, fila_cab, ultima,
                'No hay asistencias en el rango y el alcance elegidos.',
                fmt['vacio'])
            return

        sheet.write(fila_cab, 0, 'EMPLEADO', fmt['cab_texto'])
        sheet.write(fila_cab, 1, 'ÁREA', fmt['cab_texto'])

        for i, (_clave, etiqueta) in enumerate(self.METRICAS):
            sheet.write(fila_cab, 2 + i, etiqueta, fmt['cab_metrica'])

        if con_horas:
            sheet.write(fila_cab, 8, 'H. TRABAJADAS', fmt['cab_wh'])

        sheet.set_row(fila_cab, 32)

        for i, datos in enumerate(empleados):
            fila = fila_cab + 1 + i
            banda = i % 2

            sheet.write(fila, 0, datos['name'], fmt['texto'][banda])
            sheet.write(fila, 1, datos['area'], fmt['texto'][banda])

            for col, (clave, _etiqueta) in enumerate(self.METRICAS):
                sheet.write_number(
                    fila, 2 + col, datos[clave], fmt['entero'][banda])

            if con_horas:
                sheet.write_number(
                    fila, 8, excel.horas_a_excel(datos['wh']),
                    fmt['horas'][banda])

        fila = fila_cab + 1 + len(empleados)
        sheet.write(fila, 0, 'TOTAL (%s)'
                    % self._plural(len(empleados), 'empleado', 'empleados'),
                    fmt['total_texto'])
        sheet.write(fila, 1, '', fmt['total_texto'])

        for col, (clave, _etiqueta) in enumerate(self.METRICAS):
            sheet.write_number(
                fila, 2 + col, sum(d[clave] for d in empleados),
                fmt['total_entero'])

        if con_horas:
            sheet.write_number(
                fila, 8, excel.horas_a_excel(sum(d['wh'] for d in empleados)),
                fmt['total_wh'])

        # Igual que en Resumen: solo las filas. La columna congelada deja
        # una línea vertical entre A y B, y la tabla entra sin desplazarse.
        sheet.freeze_panes(fila_cab + 1, 0)
        sheet.autofilter(fila_cab, 0, fila - 1, ultima)

    def _agrupar_por_area(self, por_empleado, n_dias):
        """Empleados agrupados por su área habitual.

        Devuelve [(area, totales, [empleados])] ordenado por nombre de área,
        con "Sin área asignada" siempre al final: no es un área más, es una
        ficha a completar, y mezclada alfabéticamente se pierde de vista.
        """
        claves = ('wh', 'ot', 'hh', 'marcas') + tuple(
            clave for clave, _etiqueta in self.METRICAS)

        areas = {}

        for datos in por_empleado.values():
            area = areas.setdefault(
                datos['area'],
                dict({clave: 0 for clave in claves}, empleados=[]))

            for clave in claves:
                area[clave] += datos[clave]

            area['empleados'].append(datos)

        for datos in areas.values():
            datos['empleados'].sort(key=lambda d: d['name'])
            self._derivar_area(datos, n_dias)

        return sorted(
            areas.items(),
            key=lambda kv: (kv[0] == self.SIN_AREA, kv[0].lower()))

    def _derivar_area(self, datos, n_dias):
        """Los dos porcentajes con los que se lee el resumen por área.

        Ni el total de jornadas ni el promedio por persona servían. El
        total no se puede comparar -Ventas son diez personas y Recepción
        una, así que Ventas siempre gana- y el promedio obliga a hacer la
        cuenta contra la duración del período cada vez que se mira una
        fila: "4,4" no significa nada hasta acordarse de que el período
        tenía cinco días.

        Dos porcentajes lo resuelven, y se leen como una frase: "vinieron
        el 89% de los días y el 94% de esas veces llegaron en hora".

        * `pct_asistencia`: cuánto de lo esperado se trabajó.
        * `pct_a_tiempo`: de lo trabajado, cuánto empezó en hora.

        El denominador de la asistencia es aproximado a propósito: son los
        días laborales del período por la cantidad de gente del área. A
        quien entró a mitad del período le va a dar más bajo de lo justo.
        Afinarlo pediría la fecha de ingreso y el horario de cada uno, y
        para leer un resumen por área no hace falta tanta precisión.
        """
        cantidad = len(datos['empleados'])
        jornadas = datos['dias']
        esperadas = cantidad * n_dias

        datos['dias_periodo'] = n_dias
        datos['pct_asistencia'] = (jornadas / esperadas) if esperadas else 0.0
        datos['pct_a_tiempo'] = (
            (datos['a_tiempo'] / jornadas) if jornadas else 0.0)

    def _write_area_sheet(self, workbook, attendances, por_empleado,
                          n_dias):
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
        con_horas = self._muestra_horas()

        # Dos tablas apiladas con anchos distintos: arriba los totales por
        # área, abajo el detalle desplegable. Los anchos son un compromiso,
        # y la última columna depende de si el reporte lleva horas.
        ultima = max(
            len(self._columnas_area()) - 1,
            self._col_detalle(con_horas)['sede'])

        sheet.set_column(0, 0, 46)
        sheet.set_column(1, 1, 13)
        sheet.set_column(2, 3, 12)
        sheet.set_column(4, 7, 15)
        sheet.set_column(8, 9, 13)
        sheet.set_column(10, ultima, 16)
        sheet.set_row(0, 32)
        sheet.set_row(1, 24)

        fmt = self._formatos_resumen(workbook)
        fmt_area, fmt_area_num, fmt_area_int = self._formatos_area(workbook)
        fmt_emp, fmt_emp_horas, fmt_emp_int = self._formatos_empleado(workbook)

        sheet.merge_range(0, 0, 0, ultima, 'SEBIGUS SRL', fmt['titulo'])
        sheet.merge_range(
            1, 0, 1, ultima, 'ASISTENCIAS POR ÁREA', fmt['subtitulo'])
        sheet.merge_range(
            2, 0, 2, ultima,
            self._linea_rango(n_dias),
            fmt['rango'])

        areas = self._agrupar_por_area(por_empleado, n_dias)

        if not areas:
            sheet.merge_range(
                4, 0, 4, ultima,
                'No hay asistencias en el rango y el alcance elegidos.',
                fmt['vacio'])
            return

        # Las marcas de cada empleado. Acá el orden es ASCENDENTE porque la
        # sección se lee como una semana -lunes a viernes-, no como el
        # historial al revés que mostraba la hoja de detalle.
        marcas_por_empleado = {}
        for att in attendances:
            marcas_por_empleado.setdefault(att.employee_id.id, []).append(att)

        # `not a.check_in` y no `is None`: en Odoo un Datetime vacío se lee
        # False, nunca None, y check_in puede estar vacío a propósito -la
        # jornada de quien no fichó al entrar se registra desde la salida-.
        # Con `is None` la primera clave daba siempre False y Python
        # terminaba comparando False contra un datetime: TypeError que se
        # llevaba puesto el reporte entero y, con él, el mail del cron.
        for lista in marcas_por_empleado.values():
            lista.sort(key=lambda a: (
                not a.check_in, a.check_in or a.check_out or datetime.min))

        # ---------------- Totales por área ----------------
        #
        # Las seis métricas van entre EMPLEADOS y las horas: se leen de
        # izquierda a derecha como "cuántos son, cómo vinieron, cuánto
        # trabajaron".
        fila_cab = 4
        columnas = self._columnas_area()

        estilos_cab = {'wh': 'cab_wh', 'ot': 'cab_ot', 'hh': 'cab_hh',
                       'area': 'cab_texto', 'empleados': 'cab_texto',
                       'marcas': 'cab_texto'}

        for col, (etiqueta, clave, _tipo) in enumerate(columnas):
            sheet.write(fila_cab, col, etiqueta,
                        fmt[estilos_cab.get(clave, 'cab_metrica')])

        # Las cabeceras tienen `text_wrap`: sin alto propio, la fila mide
        # una linea y los titulos largos salen cortados.
        sheet.set_row(fila_cab, 32)

        formatos = {'entero': 'entero', 'decimal': 'decimal',
                    'porcentaje': 'porcentaje', 'horas': 'horas'}

        for i, (area, datos) in enumerate(areas):
            fila = fila_cab + 1 + i
            banda = i % 2
            valores = dict(datos, area=area, empleados=len(datos['empleados']))

            for col, (_etiqueta, clave, tipo) in enumerate(columnas):
                if tipo == 'texto':
                    sheet.write(fila, col, valores[clave], fmt['texto'][banda])
                elif tipo == 'horas':
                    sheet.write_number(
                        fila, col, excel.horas_a_excel(valores[clave]),
                        fmt['horas'][banda])
                elif (tipo == 'porcentaje' and clave == 'pct_a_tiempo'
                        and not valores['dias']):
                    # Un área sin ninguna jornada no tiene puntualidad que
                    # medir. Un 0% ahí se lee como "llegaron todos tarde",
                    # que es lo contrario de lo que pasó.
                    sheet.write(fila, col, '—', fmt['porcentaje'][banda])
                else:
                    sheet.write_number(
                        fila, col, valores[clave], fmt[formatos[tipo]][banda])

        # ---------------- Fila de total ----------------
        #
        # Los dos porcentajes se rehacen desde los totales. Promediar los
        # porcentajes de cada área le daría el mismo peso a una de diez que
        # a una de uno, y el resultado no sería el porcentaje de nadie.
        fila_total = fila_cab + 1 + len(areas)

        empleados_total = sum(len(d['empleados']) for _a, d in areas)
        jornadas_total = sum(d['dias'] for _a, d in areas)
        a_tiempo_total = sum(d['a_tiempo'] for _a, d in areas)
        esperadas_total = empleados_total * n_dias

        derivados = {
            'area': 'TOTAL (%s)' % self._plural(len(areas), 'área', 'áreas'),
            'empleados': empleados_total,
            # No se suma: son los mismos días para todas las áreas, y
            # sumarlos daría los días multiplicados por la cantidad de
            # áreas, que no es nada.
            'dias_periodo': n_dias,
            'pct_asistencia': (jornadas_total / esperadas_total
                               if esperadas_total else 0.0),
            'pct_a_tiempo': (a_tiempo_total / jornadas_total
                             if jornadas_total else 0.0),
        }

        estilos_total = {'wh': 'total_wh', 'ot': 'total_ot', 'hh': 'total_hh'}

        for col, (_etiqueta, clave, tipo) in enumerate(columnas):
            if tipo == 'texto':
                sheet.write(fila_total, col, derivados[clave],
                            fmt['total_texto'])
                continue

            if clave in derivados:
                valor = derivados[clave]
            else:
                valor = sum(d[clave] for _a, d in areas)

            if tipo == 'horas':
                sheet.write_number(
                    fila_total, col, excel.horas_a_excel(valor),
                    fmt[estilos_total[clave]])
            elif tipo == 'decimal':
                sheet.write_number(fila_total, col, valor, fmt['total_decimal'])
            elif tipo == 'porcentaje':
                sheet.write_number(
                    fila_total, col, valor, fmt['total_porcentaje'])
            else:
                sheet.write_number(fila_total, col, valor, fmt['total_entero'])

        self._insert_area_chart(workbook, sheet, fila_cab, len(areas))
        self._insert_metric_charts(workbook, sheet, fila_cab, len(areas))

        # ---------------- Detalle desplegable ----------------
        # Debajo de los tres gráficos: el principal 460 px y los dos de
        # abajo 430, a unos 19 px por fila.
        fila = fila_total + 54

        cd = self._col_detalle(con_horas)

        sheet.merge_range(
            fila, 0, fila, ultima, 'DETALLE POR ÁREA', fmt['subtitulo'])
        fila += 1
        fila_cab_detalle = fila

        cabeceras = [
            (cd['jerarquia'], 'ÁREA / EMPLEADO / DÍA', 'cab_texto'),
            (cd['fecha'], 'FECHA', 'cab_texto'),
            (cd['entrada'], 'ENTRADA', 'cab_texto'),
            (cd['salida'], 'SALIDA', 'cab_texto'),
        ]

        if con_horas:
            cabeceras += [
                (cd['wh'], 'H. TRABAJADAS', 'cab_wh'),
                (cd['ot'], 'H. 50%', 'cab_ot'),
                (cd['hh'], 'H. 100%', 'cab_hh'),
            ]

        cabeceras += [
            (cd['estado'], 'ESTADO', 'cab_texto'),
            (cd['tipo'], 'TIPO', 'cab_texto'),
            (cd['turno'], 'TURNO', 'cab_texto'),
            (cd['sede'], 'ESTABLECIMIENTO', 'cab_texto'),
        ]

        for col, titulo, estilo in cabeceras:
            sheet.write(fila, col, titulo, fmt[estilo])
        sheet.set_row(fila, 32)
        fila += 1

        estados = dict(
            self.env['hr.attendance']._fields['type_income'].selection)

        for area, datos in areas:
            # Las cantidades van en el texto y no en columnas propias: acá
            # las columnas son FECHA y ENTRADA, y un "7" debajo de ellas se
            # lee como un dato de la marca, no como el plantel del área.
            # Los totales en columna están en la tabla de arriba.
            sheet.write(
                fila, cd['jerarquia'],
                '%s   ·   %s · %s'
                % (area,
                   self._plural(len(datos['empleados']), 'empleado', 'empleados'),
                   self._plural(datos['dias'], 'día trabajado',
                                'días trabajados')),
                fmt_area)
            for nombre in ('fecha', 'entrada', 'salida'):
                sheet.write_blank(fila, cd[nombre], None, fmt_area)

            if con_horas:
                for clave in ('wh', 'ot', 'hh'):
                    sheet.write_number(
                        fila, cd[clave], excel.horas_a_excel(datos[clave]),
                        fmt_area_num)

            for nombre in ('estado', 'tipo', 'turno', 'sede'):
                sheet.write_blank(fila, cd[nombre], None, fmt_area)
            fila += 1

            for emp_datos in datos['empleados']:
                # `level: 1` cuelga al empleado de su área
                sheet.set_row(fila, None, None, {'level': 1})
                # El resumen de la persona va en el texto: cuántos días
                # trabajó y, si hubo, cuántas llegadas tarde y salidas
                # anticipadas. Es lo que se busca al desplegar el área.
                aparte = []

                if emp_datos['tarde']:
                    aparte.append(self._plural(
                        emp_datos['tarde'], 'llegada tarde', 'llegadas tarde'))

                if emp_datos['anticipadas']:
                    aparte.append(self._plural(
                        emp_datos['anticipadas'], 'salida anticipada',
                        'salidas anticipadas'))

                resumen = self._plural(
                    emp_datos['dias'], 'día trabajado', 'días trabajados')

                if aparte:
                    resumen += ' · ' + ' · '.join(aparte)

                sheet.write(
                    fila, cd['jerarquia'],
                    '   %s   ·   %s' % (emp_datos['name'], resumen), fmt_emp)

                for nombre in ('fecha', 'entrada', 'salida'):
                    sheet.write_blank(fila, cd[nombre], None, fmt_emp)

                if con_horas:
                    for clave in ('wh', 'ot', 'hh'):
                        sheet.write_number(
                            fila, cd[clave], excel.horas_a_excel(emp_datos[clave]),
                            fmt_emp_horas)

                sheet.write_blank(fila, cd['estado'], None, fmt_emp)
                sheet.write(fila, cd['tipo'], emp_datos['tipo'], fmt_emp)
                sheet.write(fila, cd['turno'], emp_datos['turno'], fmt_emp)
                sheet.write(fila, cd['sede'], emp_datos['sede'], fmt_emp)
                fila += 1

                marcas = marcas_por_empleado.get(emp_datos['id'], [])

                for i, att in enumerate(marcas):
                    # `level: 2`: los días cuelgan del empleado
                    banda = i % 2
                    sheet.set_row(fila, None, None, {'level': 2})
                    sheet.write(fila, cd['jerarquia'],
                                '      %s' % self._etiqueta_dia(att),
                                fmt['texto'][banda])

                    if att.check_in_date:
                        sheet.write_datetime(fila, cd['fecha'], att.check_in_date,
                                             fmt['fecha_corta'][banda])
                    else:
                        sheet.write_blank(fila, cd['fecha'], None,
                                          fmt['texto'][banda])

                    ci = self._to_local(att.check_in)
                    co = self._to_local(att.check_out)

                    # La entrada se pinta si llegó tarde y la salida si se
                    # fue antes: es lo que se busca al abrir el detalle, y
                    # leerlo en la columna ESTADO obliga a cruzar la fila.
                    fmt_in = (fmt['hora_tarde'][banda] if att.hours_late
                              else fmt['texto'][banda])
                    fmt_out = (fmt['hora_anticipada'][banda] if att.early_leave
                               else fmt['texto'][banda])

                    sheet.write(fila, cd['entrada'],
                                ci.strftime('%H:%M') if ci else '—', fmt_in)
                    sheet.write(fila, cd['salida'],
                                co.strftime('%H:%M') if co else '—', fmt_out)

                    if con_horas:
                        for clave, valor in (('wh', att.worked_hours),
                                             ('ot', att.overtime),
                                             ('hh', att.holiday_hours)):
                            sheet.write_number(
                                fila, cd[clave], excel.horas_a_excel(valor or 0.0),
                                fmt['horas'][banda])

                    sheet.write(fila, cd['estado'],
                                estados.get(att.type_income, ''),
                                fmt['texto'][banda])
                    for nombre in ('tipo', 'turno', 'sede'):
                        sheet.write_blank(fila, cd[nombre], None,
                                          fmt['texto'][banda])
                    fila += 1

        # Sin `freeze_panes`: la hoja tiene el resumen, el gráfico y el
        # detalle apilados, así que congelar la cabecera del detalle dejaba
        # fijas las ~43 filas de arriba y una franja mínima para scrollear.
        # Para que las cabeceras se repitan al imprimir se usa `repeat_rows`,
        # que no ocupa pantalla.
        sheet.repeat_rows(fila_cab_detalle)

    def _plural(self, cantidad, singular, plural):
        return '%s %s' % (cantidad, singular if cantidad == 1 else plural)

    def _linea_rango(self, n_dias=None):
        """El renglón bajo el título: período, alcance y días laborales.

        Los días van ahí porque sin ellos el promedio por persona no se
        puede leer: un porcentaje de asistencia necesita contra cuántos
        días se calculó. En la hoja por área además va en su propia
        columna; acá alcanza con el renglón.

        Se cuentan los días que efectivamente tuvieron marcas y no los
        del rango: entre el 31/08 y el 09/09 hay diez, pero dos son fin
        de semana y a nadie se le reclama haber faltado un domingo.
        """
        partes = [
            'Del %s al %s' % (self.date_start.strftime('%d/%m/%Y'),
                              self.date_end.strftime('%d/%m/%Y')),
            self._scope_label(),
        ]

        if n_dias is not None:
            partes.append(self._plural(n_dias, 'día laboral',
                                       'días laborales'))

        return '  ·  '.join(partes)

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
        """El gráfico principal de la hoja, según el tipo de reporte.

        En fijos son días trabajados repartidos entre puntuales y tarde:
        no hay horas que graficar y esa es la lectura que se busca. En
        eventuales se mantienen las horas, que es lo que se liquida.
        """
        if not n_areas:
            return

        con_horas = self._muestra_horas()

        if con_horas:
            chart = workbook.add_chart({'type': 'column', 'subtype': 'stacked'})

            for nombre, clave, color in (
                    ('H. Trabajadas', 'wh', excel.TURQUESA),
                    ('H. 50%', 'ot', excel.NARANJA),
                    ('H. 100%', 'hh', excel.ROSA)):
                columna = self._col_area(clave)
                chart.add_series({
                    'name': nombre,
                    'categories': ['Por Área', fila_cab + 1, 0,
                                   fila_cab + n_areas, 0],
                    'values': ['Por Área', fila_cab + 1, columna,
                               fila_cab + n_areas, columna],
                    'fill': {'color': color},
                    'border': {'none': True},
                })

            chart.set_title({
                'name': 'Horas por área',
                'name_font': {'color': excel.PURPURA, 'size': 14,
                              'bold': True},
            })
            chart.set_y_axis({'name': 'Horas', 'num_format': '[h]:mm'})
            chart.set_legend({'position': 'bottom'})
        else:
            # Puntualidad y no jornadas: apiladas, Ventas -diez personas-
            # tapaba a Recepción -una- aunque Recepción viniera peor. El
            # porcentaje pone a las áreas en la misma escala, que es de lo
            # que se trata un resumen por área.
            columna = self._col_area('pct_a_tiempo')

            chart = workbook.add_chart({'type': 'column'})
            chart.add_series({
                'name': 'Puntualidad',
                'categories': ['Por Área', fila_cab + 1, 0,
                               fila_cab + n_areas, 0],
                'values': ['Por Área', fila_cab + 1, columna,
                           fila_cab + n_areas, columna],
                'fill': {'color': excel.TURQUESA},
                'border': {'none': True},
                'data_labels': {'value': True, 'num_format': '0%'},
            })

            chart.set_title({
                'name': 'Puntualidad por área',
                'name_font': {'color': excel.PURPURA, 'size': 14,
                              'bold': True},
            })
            chart.set_y_axis({'name': 'Llegadas en hora', 'num_format': '0%',
                              'min': 0, 'max': 1,
                              'major_gridlines': {'visible': True}})
            chart.set_legend({'none': True})

        chart.set_chartarea({'border': {'none': True}})
        chart.set_size({'width': 1200, 'height': 460})

        sheet.insert_chart(fila_cab + n_areas + 3, 0, chart)

    def _insert_metric_charts(self, workbook, sheet, fila_cab, n_areas):
        """Llegadas tarde y salidas anticipadas, por área.

        Van en dos gráficos separados y no en uno apilado: son dos
        problemas distintos -uno de llegada, otro de salida- y apilarlos
        sugiere un total que no significa nada.

        Uno al lado del otro, debajo del principal.
        """
        if not n_areas:
            return

        ANCHO = 720

        # Debajo del gráfico principal, que mide 460 px: a unos 19 px por
        # fila son 25, más las 3 de separación que ya tenía.
        fila = fila_cab + n_areas + 28

        for i, (clave, titulo, color) in enumerate((
                ('tarde', 'Llegadas tarde por área', excel.NARANJA),
                ('anticipadas', 'Salidas anticipadas por área', excel.ROSA))):
            columna = self._col_area(clave)

            chart = workbook.add_chart({'type': 'column'})
            chart.add_series({
                'name': titulo,
                'categories': ['Por Área', fila_cab + 1, 0,
                               fila_cab + n_areas, 0],
                'values': ['Por Área', fila_cab + 1, columna,
                           fila_cab + n_areas, columna],
                'fill': {'color': color},
                'border': {'none': True},
                'data_labels': {'value': True},
            })

            chart.set_title({
                'name': titulo,
                'name_font': {'color': excel.PURPURA, 'size': 13, 'bold': True},
            })
            # Entero: son días contados, no horas. Sin esto Excel les pone
            # decimales y "2,5 llegadas tarde" no quiere decir nada.
            chart.set_y_axis({'name': 'Días', 'num_format': '0',
                              'major_gridlines': {'visible': True}})
            chart.set_legend({'none': True})
            chart.set_chartarea({'border': {'none': True}})
            chart.set_size({'width': ANCHO, 'height': 430})

            # Los dos anclados a la columna A y separados con `x_offset`,
            # no en columnas distintas: el ancho de una columna depende de
            # lo que tenga cargado, así que anclar el segundo a la columna
            # 10 lo dejaba a media pantalla del primero.
            sheet.insert_chart(fila, 0, chart, {'x_offset': i * (ANCHO + 12)})

    def _crear_adjunto(self, contenido, nombre):
        return self.env['ir.attachment'].create({
            'name': nombre,
            'type': 'binary',
            # Sin `store_fname`: lo arma el filestore a partir de `datas`.
            'datas': base64.b64encode(contenido),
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
