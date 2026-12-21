from odoo import api, fields, models
from odoo.exceptions import ValidationError


class TransferForecastTarget(models.Model):
    _name = 'ff.transfer.forecast.target'
    _description = 'Transfer Forecast Category Target'
    _rec_name = 'category_id'
    _order = 'company_id, category_id, warehouse_id'
    _check_company_auto = True

    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company, index=True)
    category_id = fields.Many2one('product.category', required=True, ondelete='restrict', index=True,
        help='Applies to this category and its child categories.')
    warehouse_id = fields.Many2one('stock.warehouse', ondelete='restrict', check_company=True, index=True,
        domain="[('company_id', '=', company_id)]",
        help='Leave empty to apply to every warehouse in this company.')
    target_qty = fields.Float(string='Opening Target', required=True, digits='Product Unit',
        help='Target in each product’s own stock unit. A category containing mixed units uses the same number for each unit.')

    _target_unique = models.Constraint(
        'UNIQUE NULLS NOT DISTINCT (company_id, category_id, warehouse_id)',
        'A target already exists for this company, category and warehouse.',
    )
    _target_nonnegative = models.Constraint('CHECK (target_qty >= 0)', 'The opening target cannot be negative.')

    @api.constrains('target_qty')
    def _check_target_qty(self):
        from math import isfinite
        for rule in self:
            if not isfinite(rule.target_qty) or rule.target_qty < 0:
                raise ValidationError(self.env._('The opening target must be a finite nonnegative quantity.'))
