# -*- coding: utf-8 -*-
{
    'name': "stock_erp",

    'summary': """
        Stock Teórico""",

    'description': """
        Long description of module's purpose
    """,

    'author': "Ezequiel Tarsitano",
    'website': "http://www.yourcompany.com",

    # Categories can be used to filter modules in modules listing
    # Check https://github.com/odoo/odoo/blob/15.0/odoo/addons/base/data/ir_module_category_data.xml
    # for the full list
    'category': 'Uncategorized',
    'version': '0.1',

    # any module necessary for this one to work correctly
    'depends': ['base', 'product', 'stock', 'sale', 'digipwms-mainv2', 'mail', 'wms_enhancement'],

    # always loaded
    'data': [
        'security/ir.model.access.csv',
        'data/actions.xml',
        'data/groups.xml',
        'data/stock_erp_alert.xml',
        'views/stock_season_views.xml',
        'views/product_template_views.xml',
        'views/sale_order_views.xml',
        'views/views.xml',
        'views/templates.xml',
    ],
    # only loaded in demonstration mode
    'demo': [
        'demo/demo.xml',
    ],
}
