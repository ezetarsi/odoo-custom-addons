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

# Tipos de catálogo que por defecto necesitan una unidad física detrás.
TYPES_REQUIRING_ASSET = ('product',)
