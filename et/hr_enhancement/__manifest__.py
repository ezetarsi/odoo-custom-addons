# -*- coding: utf-8 -*-
{
    'name': "hr_enhancement",

    'summary': """
        Short (1 phrase/line) summary of the module's purpose, used as
        subtitle on modules listing or apps.openerp.com""",

    'description': """
        Este modulo integra en empleados el modulo de recursos humanos.
    """,

    'author': "Sebigus",
    'website': "http://www.yourcompany.com",

    # Categories can be used to filter modules in modules listing
    # Check https://github.com/odoo/odoo/blob/15.0/odoo/addons/base/data/ir_module_category_data.xml
    # for the full list
    'category': 'Uncategorized',
    'version': '0.1',

    # any module necessary for this one to work correctly
    # `purchase` entra solo por el menú: las solicitudes de compra del
    # portal aterrizan colgadas de la app de Compras. El modelo, los grupos
    # y los permisos son propios; no se toca purchase.order.
    'depends': ['hr', 'base', 'web', 'website', 'hr_attendance', 'mail', 'it_inside_enhancement', 'purchase'],

    # always loaded
    'data': [
        #Seguridad
        'security/hr_enhancement_groups.xml',
        'security/hr_enhancement_rules.xml',
        'security/ir.model.access.csv',
        #Datos iniciales
        'data/res_groups_data.xml',
        #Ingreso de datos por defecto
        'data/hr_license_type_data.xml',
        'data/hr_prepaid_plan_data.xml',
        'data/hr_request_type_data.xml',
        'data/hr_salary_concept_data.xml',
        'data/hr_attendance_cron.xml',
        'data/action_hr_payroll_salary.xml',
        #Migraciones de datos (idempotentes, corren en cada actualización)
        'data/hr_employee_reader_migration.xml',
        'data/hr_work_schedule_defaults.xml',
        'data/hr_work_schedule_saturday_migration.xml',
        'data/hr_attendance_work_site_migration.xml',
        'data/purchase_request_group_seed.xml',
        'data/purchase_request_photo_migration.xml',
        'data/purchase_request_type_migration.xml',
        #Vistas
        # El menú raíz va primero: hay vistas más abajo que ya cuelgan sus
        # menús de la app RRHH y el padre tiene que existir antes.
        'views/menu_root.xml',
        'views/hr_gerente_views.xml',
        'views/hr_org_chart_views.xml',
        'views/hr_website_menu_views.xml',
        'views/hr_sebigus_portal_views.xml',
        'views/hr_sebigus_internal_views.xml',
        'views/it_category_portal_views.xml',
        'views/hr_work_site_views.xml',
        'views/hr_license_views.xml',
        'views/hr_absence_views.xml',
        'views/hr_prepaid_plan_views.xml',
        'views/hr_request_views.xml',
        'views/hr_location_views.xml',
        'views/hr_employee_config_hours_laboral_wizard_views.xml',
        'views/hr_employee_form_views.xml',
        'views/hr_employee_self_views.xml',
        'views/hr_employee_site_views.xml',
        'views/hr_employee_children_views.xml',
        'views/hr_employee_document_views.xml',
        'views/hr_employee_sin_marcar_views.xml',
        'views/hr_employee_baja_views.xml',
        'views/hr_season_labor_cost_views.xml',
        'views/hr_license_type_views.xml',
        'views/hr_employee_salary_views.xml',
        'views/hr_payroll_salary_views.xml',
        'views/hr_salary_slip_views.xml',
        'views/hr_work_schedule_views.xml',
        'views/hr_attendance_views.xml',
        'views/hr_holiday_custom_views.xml',
        'views/hr_temp_attendance_views.xml',
        'views/hr_report_attendance_wizard_views.xml',
        'views/hr_report_liquidation_wizard_views.xml',
        'views/hr_attendance_create_wizard_views.xml',
        'views/hr_attendance_absence_wizard_views.xml',
        'views/hr_attendance_import_wizard_views.xml',
        'views/hr_employee_offboard_masive_wizard_views.xml',
        'views/hr_salary_increase_wizard_views.xml',
        'views/hr_overtime_request_views.xml',
        'views/purchase_internal_request_resolve_wizard_views.xml',
        'views/purchase_internal_request_views.xml',
        'views/res_config_views.xml',
        'views/menu.xml',
    ],
    # only loaded in demonstration mode
    'demo': [
        'demo/demo.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'hr_enhancement/static/src/scss/style.scss',
            'hr_enhancement/static/src/scss/hr_org_chart.scss',
            'hr_enhancement/static/src/scss/hr_payroll.scss',
            'hr_enhancement/static/src/scss/hr_employee_form.scss',
            'hr_enhancement/static/src/scss/hr_search_panel.scss',
            'hr_enhancement/static/src/scss/hr_attendance_kanban.scss',
            'hr_enhancement/static/src/js/attendance_list_button.js',
            'hr_enhancement/static/src/js/hr_org_chart.js',
            'hr_enhancement/static/src/js/hour_picker.js',
        ],
        'web.assets_qweb': [
            'hr_enhancement/static/src/xml/attendance_list_button.xml',
            'hr_enhancement/static/src/xml/hr_org_chart.xml',
        ],
    },
}
