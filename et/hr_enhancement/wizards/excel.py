# Paleta Sebigus: la misma del kanban de asistencias, en
# static/src/scss/hr_attendance_kanban.scss. Si allá cambian los colores,
# acá también, para que el Excel se siga viendo como el módulo.
PURPURA = '#714B67'
PURPURA_SUAVE = '#EFE9ED'
TURQUESA = '#00A09D'
TURQUESA_SUAVE = '#E0F3F2'
NARANJA = '#E07600'
NARANJA_SUAVE = '#FCEEDD'
ROSA = '#C74D8E'
ROSA_SUAVE = '#F9E7F0'
GRIS_BANDA = '#FAF8F9'
BORDE = '#D9D2D7'

# Corchetes en la hora para que acumule más de 24: sin ellos, 40 horas se
# muestran como 16:00:00.
FORMATO_HORAS = '[h]:mm:ss'


DEFAULT_TZ = 'America/Argentina/Buenos_Aires'


def zona_horaria(env):
    """Zona con la que se muestran las horas de los reportes.

    Es la de la EMPRESA y no la del usuario: los reportes que salen por
    cron corren como OdooBot, que normalmente no tiene zona cargada, y sus
    horas saldrían en UTC -tres horas corridas- mientras que las del mismo
    reporte bajado a mano saldrían bien.

    Vive acá, con el resto del armado del Excel, porque la usan los dos
    reportes: si cada uno tuviera la suya, el mismo horario podría salir
    distinto en cada archivo.
    """
    import pytz

    nombre = env.company.partner_id.tz or DEFAULT_TZ

    try:
        return pytz.timezone(nombre)
    except pytz.UnknownTimeZoneError:
        return pytz.timezone(DEFAULT_TZ)


def a_local(dt, tz):
    """Datetime de Odoo -UTC, sin zona- a la zona del reporte."""
    import pytz

    if not dt:
        return None

    return pytz.utc.localize(dt).astimezone(tz)


def horas_a_excel(horas):
    """Horas float -> fracción de día, que es como Excel guarda una hora.

    Se escribe como NÚMERO y se muestra con `FORMATO_HORAS`. Si se escribiera
    el texto "08:30:00" los gráficos verían cero en todas las series.
    """
    return (horas or 0.0) / 24.0


def formato_encabezado(workbook):
    return workbook.add_format({
        'bold': True,
        'border': 1,
        'align': 'center',
        'valign': 'vcenter',
    })

def formato_celda_izquierda(workbook):
    return workbook.add_format({
        'border': 1,
        'align': 'left',
        'valign': 'vcenter',
    })

def formato_celda_derecha(workbook):
    return workbook.add_format({
        'border': 1,
        'align': 'right',
        'valign': 'vcenter',
    })

def formato_celda_decimal(workbook):
    return workbook.add_format({
        'border': 1,
        'align': 'right',
        'valign': 'vcenter',
        'num_format': '#,##0.00',
    })
    
def float_to_hhmmss(hours):
    """Convierte horas float (ej 1.5) a string HH:MM:SS (01:30:00)."""
    total_seconds = int(round((hours or 0.0) * 3600))
    h = total_seconds // 3600
    m = (total_seconds % 3600) // 60
    s = total_seconds % 60
    return f"{h:02d}:{m:02d}:{s:02d}"