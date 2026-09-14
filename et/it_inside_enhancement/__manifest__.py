# -*- coding: utf-8 -*-
{
    'name': 'IT Enhancement',
    'version': '19.0.1.0.0',
    'summary': 'Mesa de ayuda IT con SLA, catálogo de equipamiento y asignaciones',
    'description': """
Mesa de ayuda interna de IT
===========================

Tickets con SLA calculado sobre el calendario laboral, prioridad derivada de
impacto por urgencia, y un circuito de equipamiento donde el estado del equipo
se deriva de la asignación viva en vez de mantenerse a mano.

Cada empleado ve el avance de sus propias solicitudes; el personal de IT ve
todo. La segmentación es por usuario, no por compañía.
""",
    'category': 'Services/Helpdesk',
    'author': 'Custom',
    'license': 'LGPL-3',
    'depends': ['base', 'mail', 'hr', 'resource'],
    'data': [
        # Los grupos primero: los ACLs y los menús los referencian.
        'security/it_security.xml',
        'security/ir.model.access.csv',
        'security/it_record_rules.xml',

        'data/mail_data.xml',
        'data/ir_sequence_data.xml',
        'data/it_stage_data.xml',
        'data/it_team_data.xml',
        'data/it_sla_data.xml',
        'data/ir_cron_data.xml',
        'data/ir_actions_data.xml',

        # Antes que las vistas: el formulario de asignación referencia la
        # acción del reporte para el botón «Imprimir acta».
        'report/it_assignment_report.xml',
        'report/it_assignment_templates.xml',
        'report/it_assignment_mail_templates.xml',

        'wizards/it_wizard_views.xml',
        'views/it_catalog_views.xml',
        'views/it_asset_views.xml',
        'views/it_assignment_views.xml',
        'views/it_kit_views.xml',
        'views/it_config_views.xml',
        'views/it_ticket_views.xml',
        'views/it_ticket_template_views.xml',
        'views/hr_employee_views.xml',
        # Último: referencia acciones de todos los archivos anteriores.
        'views/menu_views.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'it_inside_enhancement/static/src/scss/it_helpdesk.scss',
            # TODO v19 fase 4: reescribir en OWL y recién ahí volver a
            # registrarlos acá:
            #   - static/src/js/sla_countdown.js      -> widget de campo «sla_countdown»
            #   - static/src/js/it_dashboard.js       -> vista kanban js_class «it_dashboard»
            #   - static/src/js/it_catalog_overview.js -> vista kanban js_class «it_catalog_overview»
            #   - static/src/xml/it_dashboard.xml y it_catalog_overview.xml
            # Son JS legacy (odoo.define, web.AbstractField, moment) y el bundle
            # web.assets_qweb ya no existe: cargarlos rompe todo el backend en
            # 19. Mientras tanto las vistas usan widgets y vistas estándar.
        ],
    },
    'installable': True,
    'application': True,
}
