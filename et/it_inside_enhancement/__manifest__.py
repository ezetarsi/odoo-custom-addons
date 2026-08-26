# -*- coding: utf-8 -*-
{
    'name': 'IT Enhancement',
    'version': '15.0.3.1.0',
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
            'it_inside_enhancement/static/src/js/sla_countdown.js',
            'it_inside_enhancement/static/src/js/it_dashboard.js',
            'it_inside_enhancement/static/src/js/it_catalog_overview.js',
        ],
        'web.assets_qweb': [
            'it_inside_enhancement/static/src/xml/it_dashboard.xml',
            'it_inside_enhancement/static/src/xml/it_catalog_overview.xml',
        ],
    },
    'installable': True,
    'application': True,
}
