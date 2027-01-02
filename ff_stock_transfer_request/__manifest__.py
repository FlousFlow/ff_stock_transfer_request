{
    'name': 'Stock Transfer Requests',
    'version': '20.0.1.0.73',
    'category': 'Inventory/Inventory',
    'summary': 'Controlled branch replenishment requests using native stock operations',
    'description': """
Stock Transfer Requests
=======================
Controlled inter-warehouse replenishment workflow for Odoo 20 Community.

Create requests, prepare native shipments, confirm actual receipts, trace
returns, calculate net quantities, and create safe draft reorders without
granting unrestricted Inventory access. Arabic translations, warehouse-based User and Manager roles, managed activities,
and manager-only performance reporting are included.
    """,
    'author': 'Flous Flow',
    'website': 'https://flousflow.com',
    'maintainers': ['Flous Flow'],
    'license': 'LGPL-3',
    'external_dependencies': {'python': ['xlsxwriter']},
    'depends': ['stock', 'stock_account', 'sale_stock', 'point_of_sale', 'pos_stock', 'mail'],
    'data': [
        'security/security.xml',
        'security/ir.access.csv',
        'data/sequence.xml',
        'data/mail_activity_types.xml',
        'data/ir_cron.xml',
        'report/transfer_statement.xml',
        'views/stock_transfer_request_views.xml',
        'views/transfer_assignment_views.xml',
        'views/transfer_performance_report_views.xml',
        'views/stock_transfer_request_wizard_views.xml',
        'views/res_config_settings_views.xml',
        'views/pos_config_views.xml',
        'views/stock_warehouse_views.xml',
        'views/automatic_route_operations_views.xml',
        'views/stock_balance_report_views.xml',
        'views/forecast_target_views.xml',
    ],
    'demo': [],
    'images': ['static/description/banner.jpg'],
    'assets': {
        'web.assets_backend': [
            'ff_stock_transfer_request/static/src/js/request_line_keyboard.js',
            'ff_stock_transfer_request/static/src/xml/request_line_keyboard.xml',
            'ff_stock_transfer_request/static/src/scss/request_line_keyboard.scss',
        ],
        'point_of_sale._assets_pos': [
            'ff_stock_transfer_request/static/src/app/components/product_card.xml',
            'ff_stock_transfer_request/static/src/app/services/pos_store.js',
        ],
    },
    'installable': True,
    'application': True,
}
