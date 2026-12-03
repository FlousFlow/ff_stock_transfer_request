from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    ff_main_warehouse_id = fields.Many2one(
        'stock.warehouse',
        string='Main Source Warehouse',
        config_parameter='ff_stock_transfer_request.main_warehouse_id',
        domain="[('company_id', '=', company_id)]",
        help='Default source warehouse for stock transfer requests in this company.',
    )
    ff_transit_location_id = fields.Many2one(
        'stock.location',
        string='Transfer Transit Location',
        config_parameter='ff_stock_transfer_request.transit_location_id',
        domain="[('usage', '=', 'transit'), '|', ('company_id', '=', company_id), ('company_id', '=', False)]",
        help='Optional transit location. If empty, the company internal transit location is used.',
    )
