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