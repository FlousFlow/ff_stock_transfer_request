from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError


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

    def write(self, vals):
        keys = {'ff_transfer_request_main_warehouse_id', 'ff_transfer_request_transit_location_id'}
        if keys.intersection(vals) and not self.env.su:
            if not self.env.user.has_group('ff_stock_transfer_request.group_transfer_request_manager'):
                raise AccessError(_('Only transfer request managers can change transfer assignments.'))
        result = super().write(vals)
        if 'ff_transfer_request_main_warehouse_id' in vals:
            self.env.transaction.invalidate_access_cache()
            self.env.transaction.invalidate_ormcache('default')
            if self.env.registry.ready:
                self.env['ff.stock.transfer.request']._sync_transfer_assignment_changes(self.ids)
        return result

    @api.constrains('ff_transfer_request_main_warehouse_id', 'ff_transfer_request_transit_location_id')
    def _check_transfer_configuration(self):
        for company in self.sudo():
            warehouse = company.ff_transfer_request_main_warehouse_id
            transit = company.ff_transfer_request_transit_location_id
            if warehouse and warehouse.company_id != company:
                raise ValidationError(_('Both warehouses must belong to the request company.'))
            if transit and (transit.usage != 'transit' or (transit.company_id and transit.company_id != company)):
                raise ValidationError(_('Configure a valid transit location before shipping requests.'))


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
