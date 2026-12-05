from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    ff_transfer_request_main_warehouse_id = fields.Many2one(
        'stock.warehouse', string='Main Source Warehouse', check_company=True,
        domain="[('company_id', '=', id)]",
        help='Main warehouse that prepares branch transfer requests for this company.',
    )
    ff_transfer_request_transit_location_id = fields.Many2one(
        'stock.location', string='Transfer Transit Location', check_company=True,
        domain="[('usage', '=', 'transit'), '|', ('company_id', '=', id), ('company_id', '=', False)]",
        help='Optional transit location. If empty, the company internal transit location is used.',
    )


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    ff_main_warehouse_id = fields.Many2one(
        'stock.warehouse',
        string='Main Source Warehouse',
        related='company_id.ff_transfer_request_main_warehouse_id',
        readonly=False,
        domain="[('company_id', '=', company_id)]",
        help='Default source warehouse for stock transfer requests in this company.',
    )
    ff_transit_location_id = fields.Many2one(
        'stock.location',
        string='Transfer Transit Location',
        related='company_id.ff_transfer_request_transit_location_id',
        readonly=False,
        domain="[('usage', '=', 'transit'), '|', ('company_id', '=', company_id), ('company_id', '=', False)]",
        help='Optional transit location. If empty, the company internal transit location is used.',
    )
