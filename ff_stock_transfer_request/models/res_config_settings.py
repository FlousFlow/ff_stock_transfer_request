from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError


class ResCompany(models.Model):
    _inherit = 'res.company'

    ff_forecast_transition_sales_days = fields.Integer(default=14, string='Sales Days for Full Forecast')
    ff_forecast_history_days = fields.Integer(default=30, string='Sales History Days')
    ff_forecast_coverage_days = fields.Integer(default=14, string='Coverage Days')
    ff_forecast_safety_days = fields.Integer(default=4, string='Safety Stock Days')

    @api.constrains('ff_forecast_history_days', 'ff_forecast_coverage_days', 'ff_forecast_safety_days', 'ff_forecast_transition_sales_days')
    def _check_forecast_days(self):
        for company in self:
            if not (1 <= company.ff_forecast_history_days <= 365
                    and 1 <= company.ff_forecast_coverage_days <= 365
                    and 0 <= company.ff_forecast_safety_days <= 365
                    and 1 <= company.ff_forecast_transition_sales_days <= company.ff_forecast_history_days):
                raise ValidationError(_('History and coverage must be 1–365 days, safety 0–365 days, and full forecast sales days between 1 and history days.'))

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

    ff_transfer_loss_account_id = fields.Many2one(
        'account.account', string='Transfer Loss Account', check_company=True, ondelete='restrict',
        domain="[('active', '=', True), ('company_ids', 'in', [id]), ('account_type', 'in', ['expense', 'expense_other', 'expense_direct_cost'])]",
        help='Expense account for approved losses during warehouse transfers.',
    )
    ff_transfer_loss_location_id = fields.Many2one(
        'stock.location', string='Transfer Loss Location', readonly=True, copy=False, check_company=True,
    )

    def _ff_check_loss_account(self):
        self.ensure_one()
        account = self.sudo().ff_transfer_loss_account_id
        if (not account or not account.active or self not in account.company_ids
                or account.account_type not in ('expense', 'expense_other', 'expense_direct_cost')):
            raise ValidationError(self.env._('Configure an active transfer loss expense account for this company.'))
        return account

    @api.constrains('ff_transfer_loss_account_id')
    def _ff_validate_loss_account(self):
        for company in self.filtered('ff_transfer_loss_account_id'):
            company._ff_check_loss_account()

    def _ff_get_loss_location(self):
        """Use a dedicated native valuation location; never rewrite historical accounts."""
        self.ensure_one()
        company = self.sudo().with_company(self)
        # Serialize creation and account changes across concurrent settlements.
        self.env.cr.execute('SELECT id FROM res_company WHERE id = %s FOR UPDATE', [company.id])
        company.invalidate_recordset(['ff_transfer_loss_account_id', 'ff_transfer_loss_location_id'])
        account = company._ff_check_loss_account()
        location = company.ff_transfer_loss_location_id
        if (not location or not location.active or location.company_id != company
                or location.usage != 'inventory' or location.valuation_account_id != account):
            location = self.env['stock.location'].sudo().with_company(company).create({
                'name': self.env._('Transfer Loss') + ' - ' + account.code,
                'usage': 'inventory',
                'company_id': company.id,
                'valuation_account_id': account.id,
            })
            company.ff_transfer_loss_location_id = location
        return location

    def write(self, vals):
        keys = {'ff_transfer_request_main_warehouse_id', 'ff_transfer_request_transit_location_id', 'ff_transfer_loss_account_id'}
        if 'ff_transfer_loss_location_id' in vals and not self.env.su:
            raise AccessError(self.env._('The transfer loss location is managed automatically.'))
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

    ff_forecast_transition_sales_days = fields.Integer(related='company_id.ff_forecast_transition_sales_days', readonly=False)
    ff_forecast_history_days = fields.Integer(related='company_id.ff_forecast_history_days', readonly=False)
    ff_forecast_coverage_days = fields.Integer(related='company_id.ff_forecast_coverage_days', readonly=False)
    ff_forecast_safety_days = fields.Integer(related='company_id.ff_forecast_safety_days', readonly=False)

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

    ff_loss_account_id = fields.Many2one(
        'account.account', string='Transfer Loss Account',
        related='company_id.ff_transfer_loss_account_id', readonly=False,
        domain="[('active', '=', True), ('company_ids', 'in', [company_id]), ('account_type', 'in', ['expense', 'expense_other', 'expense_direct_cost'])]",
        help='Expense account for approved losses during warehouse transfers.',
    )
