from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError


class TransferSupplyRoute(models.Model):
    _name = 'ff.transfer.supply.route'
    _description = 'Transfer Supply Route'
    _rec_name = 'destination_id'
    _check_company_auto = True

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    destination_id = fields.Many2one(
        'stock.warehouse', required=True, check_company=True, ondelete='restrict',
        help='Warehouse that receives products from the allowed sources.',
    )
    source_ids = fields.Many2many('stock.warehouse', 'ff_transfer_route_source_rel', 'route_id', 'warehouse_id',
                                  string='Allowed Sources', check_company=True,
                                  help='Warehouses that may supply this destination.',
                                  )
    default_source_id = fields.Many2one(
        'stock.warehouse', string='Default Source', check_company=True, ondelete='restrict',
        help='Preselected source for new requests to this destination. It must be one of the allowed sources.',
    )

    _destination_company_unique = models.Constraint(
        'unique(company_id, destination_id)', 'Only one supply route is allowed per destination and company.',
    )

    @api.constrains('company_id', 'destination_id', 'source_ids', 'default_source_id')
    def _check_sources(self):
        for route in self:
            if (not route.source_ids or route.destination_id in route.source_ids
                    or any(not wh.active or wh.company_id != route.company_id for wh in route.source_ids)
                    or not route.destination_id.active or route.destination_id.company_id != route.company_id
                    or (route.default_source_id and route.default_source_id not in route.source_ids)):
                raise ValidationError(_('Choose active sources in the same company, different from the destination. The default source must be one of them.'))

    @api.model
    def _for_destination(self, company, destination):
        return self.sudo().search([
            ('company_id', '=', company.id), ('destination_id', '=', destination.id),
        ], limit=1) if destination else self.browse()
