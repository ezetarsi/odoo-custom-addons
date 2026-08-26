# -*- coding: utf-8 -*-
"""Selecciones compartidas entre los modelos del módulo.

Viven acá para que it.sla y it.ticket declaren exactamente los mismos valores
sin que uno tenga que importar al otro (el orden de importación de models/
no lo permitiría).
"""

TICKET_PRIORITY = [
    ('0', 'Baja'),
    ('1', 'Normal'),
    ('2', 'Alta'),
    ('3', 'Urgente'),
]

TICKET_TYPE = [
    ('incident', 'Incidencia'),
    ('request', 'Solicitud'),
    ('assignment', 'Asignación'),
    ('return', 'Devolución'),
    ('maintenance', 'Mantenimiento'),
    ('change', 'Cambio'),
]

IMPACT_LEVELS = [
    ('low', 'Bajo — una persona'),
    ('medium', 'Medio — un área'),
    ('high', 'Alto — toda la empresa'),
]

URGENCY_LEVELS = [
    ('low', 'Baja — puede trabajar'),
    ('medium', 'Media — trabaja degradado'),
    ('high', 'Alta — no puede trabajar'),
]

# (impacto, urgencia) -> prioridad. La matriz del documento de diseño.
PRIORITY_MATRIX = {
    ('high', 'high'): '3',
    ('high', 'medium'): '2',
    ('high', 'low'): '1',
    ('medium', 'high'): '2',
    ('medium', 'medium'): '1',
    ('medium', 'low'): '0',
    ('low', 'high'): '1',
    ('low', 'medium'): '0',
    ('low', 'low'): '0',
}

STAGE_TYPES = [
    ('new', 'Nuevo'),
    ('in_progress', 'En curso'),
    ('waiting', 'En espera'),
    ('done', 'Resuelto'),
    ('cancelled', 'Cancelado'),
]

CLOSED_STAGE_TYPES = ('done', 'cancelled')

CATALOG_TYPES = [
    ('product', 'Producto físico'),
    ('service', 'Servicio'),
    ('license', 'Licencia'),
    ('access', 'Acceso'),
    ('other', 'Otro'),
]

# Tipos de catálogo que por defecto se entregan como equipo físico.
TYPES_REQUIRING_ASSET = ('product',)

# Cómo se rastrea cada cosa del inventario.
#
# Antes había un solo eje —«requiere unidad física» sí o no— y eso dejaba
# afuera todo lo que va a granel: una notebook merece su ficha, cincuenta
# cables de red no. Con el rastreo por cantidad el catálogo lleva el stock y
# no hace falta inventar cincuenta etiquetas.
ASSET_TRACKING = [
    ('serial', 'Uno por uno, con etiqueta y número de serie'),
    ('quantity', 'Solo cantidad en stock'),
    ('none', 'No es algo físico'),
]

# El rastreo sugerido según el tipo. Es una sugerencia: se puede cambiar.
DEFAULT_TRACKING_BY_TYPE = {
    'product': 'serial',
    'service': 'none',
    'license': 'none',
    'access': 'none',
    'other': 'quantity',
}

# Para quién es. Lo interno nunca se le entrega a una persona: vive en un
# lugar —un rack, un depósito— y por eso no puede ensuciar el stock de lo
# que sí está disponible para entregar.
CATALOG_USAGE = [
    ('user', 'Se entrega a personas'),
    ('internal', 'Uso interno de IT'),
]

# Sedes donde puede estar guardado un equipo.
#
# Va como lista fija y no como modelo porque son tres y no cambian. Si algún
# día hay que sumar una cuarta, se agrega acá y listo; si empiezan a cambiar
# seguido, conviene pasarlo a un modelo con su menú.
ASSET_LOCATIONS = [
    ('lavalle', 'LAVALLE'),
    ('deposito', 'DEPOSITO'),
    ('juramento', 'JURAMENTO'),
]

# Qué clase de aparato es cada artículo del catálogo.
#
# Es lo que decide qué ficha técnica tiene sentido: un celular no tiene placa
# de video, una CPU de escritorio no tiene pantalla y un teclado no tiene
# nada que cargar. Sin este eje la ficha sería la misma para todos y quedaría
# medio vacía en todos.
DEVICE_TYPES = [
    ('notebook', 'Notebook / portátil'),
    ('desktop', 'PC de escritorio (CPU)'),
    ('server', 'Servidor'),
    ('tablet', 'Tablet'),
    ('phone', 'Celular'),
    ('monitor', 'Monitor'),
    ('printer', 'Impresora'),
    ('network', 'Equipo de red'),
    ('component', 'Componente interno (disco, memoria)'),
    ('charger', 'Cargador / fuente de alimentación'),
    ('peripheral', 'Periférico (teclado, mouse, auriculares)'),
    ('other', 'Otro'),
]

# Los que llevan ficha técnica por unidad. Lo que queda afuera —cargadores,
# periféricos, «otro»— no cambia con el uso: todas las unidades de un modelo
# son idénticas, así que sus datos van una vez en el catálogo y no en cada
# ficha. Un cargador de 65 W es de 65 W siempre.
DEVICE_TYPES_WITH_SPECS = (
    'notebook', 'desktop', 'server', 'tablet', 'phone', 'monitor',
    'printer', 'network', 'component',
)

# Tipos de disco de una máquina. Etiquetas cortas a propósito: se muestran
# tal cual en el resumen de especificaciones y en el aviso de entrega, y ahí
# «SSD 512 GB» se lee de un vistazo y «Disco de estado sólido» no.
ASSET_STORAGE_TYPES = [
    ('ssd', 'SSD'),
    ('nvme', 'SSD NVMe'),
    ('hdd', 'HDD'),
    ('hybrid', 'SSD + HDD'),
    ('emmc', 'eMMC'),
]

# A quién se le entrega una asignación. Una impresora es de un área, no de
# una persona: nadie se la lleva a su casa cuando renuncia.
ASSIGNMENT_HOLDERS = [
    ('employee', 'Una persona'),
    ('area', 'Un área de trabajo'),
]

# ¿El empleado que recibe el equipo tiene que enterarse por correo de cada
# cambio de su asignación y de su equipo?
#
# Hoy no. En los dos modelos `user_id` es la cuenta de quien recibe, pero
# mail.thread lo lee como «el responsable del registro» y lo suscribe solo: a
# partir de ahí cada reserva, cada entrega, cada devolución y hasta un cambio
# de memoria en la ficha le mandan un correo de Odoo que nadie pidió. El aviso
# que sí se manda a propósito es el de entrega, y va a la mesa de ayuda.
#
# Para que el empleado vuelva a recibirlos, poner esto en True y actualizar el
# módulo: se restablece la suscripción automática de Odoo tal cual venía.
NOTIFY_HOLDER = False

# Grupo de soporte que recibe el aviso de cada entrega. Se busca por código
# y no por id para que sobreviva a que alguien renombre el grupo. Si no
# existe ninguno con este código, el aviso no sale pero la entrega se hace
# igual: avisar es importante, pero no tanto como registrar la entrega.
DELIVERY_NOTICE_TEAM_CODE = 'SPIT'
