{
    'name': 'returns',
    'version': '1.0',
    'category': 'Tools',
    'summary': 'Sistema de Devoluciones',
    'author': 'Ezequiel Tarsitano',
    'depends': ['base', 'account', 'stock', 'account_enhancement'],
    'data': [
        #Security
        'security/ir.model.access.csv',
        'views/returns.xml',
        'views/account_move_views.xml',
    ],
    'installable': True,
    'application': False,
}
