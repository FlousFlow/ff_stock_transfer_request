from collections import defaultdict
from math import isfinite
import logging

_logger = logging.getLogger(__name__)

from odoo import Command, api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.float_utils import float_compare, float_is_zero, float_repr
from .mail_activity import WORKFLOW_KINDS


def _check_assignment_editor(env):
    if not env.su and not env.user.has_group('ff_stock_transfer_request.group_transfer_request_manager'):
        raise AccessError(_('Only transfer request managers can change transfer assignments.'))


class ResUsers(models.Model):
    _inherit = 'res.users'

    ff_transfer_warehouse_ids = fields.Many2many(
        'stock.warehouse', 'res_users_ff_transfer_warehouse_rel', 'user_id', 'warehouse_id',
        string='Request Warehouses',
        help='Warehouses this user may request stock for in their enabled companies. If empty, the default request warehouse or standard user warehouse is used.',
    )
    ff_transfer_warehouse_id = fields.Many2one(
        'stock.warehouse', string='Default Request Warehouse', company_dependent=True,
        help='Preferred request warehouse when it is among the assigned request warehouses. If no request warehouses are assigned, this or the standard user warehouse is used.',
    )

    def _ff_request_warehouses(self):
        self.ensure_one()
        user = self.sudo()
        company = user.env.company
        warehouses = user.ff_transfer_warehouse_ids.filtered(
            lambda warehouse: warehouse.active and warehouse.company_id == company
        )
        if warehouses:
            return warehouses
        fallback = user.ff_transfer_warehouse_id or user.property_warehouse_id
        if fallback and fallback.active and fallback.company_id == company:
            return fallback
        return self.env['stock.warehouse']

    def _ff_request_warehouse(self):
        self.ensure_one()
        user = self.sudo()
        warehouses = user._ff_request_warehouses()
        preferred = user.ff_transfer_warehouse_id or user.property_warehouse_id
        return preferred if preferred in warehouses else warehouses[:1]

    def _ff_validate_transfer_warehouses(self):
        for user in self.sudo().with_context(active_test=False):
            invalid = user.ff_transfer_warehouse_ids.filtered(
                lambda warehouse: not warehouse.active or warehouse.company_id not in user.company_ids
            )
            if invalid:
                raise ValidationError(_('Request warehouses must be active and belong to one of the user\'s allowed companies.'))

    def _transfer_notification_companies(self):
        return self.sudo().with_context(active_test=False).filtered(
            lambda user: user.has_group('ff_stock_transfer_request.group_transfer_request_user')
            or user.has_group('ff_stock_transfer_request.group_transfer_request_manager')).company_ids

    @api.model_create_multi
    def create(self, vals_list):
        assignment_keys = {'ff_transfer_warehouse_id', 'ff_transfer_warehouse_ids'}
        if (not self.env.su and any(assignment_keys.intersection(vals) for vals in vals_list)
                and not self.env.user.has_group('base.group_erp_manager')):
            raise AccessError(_('Only an administrator can change the request warehouse.'))
        for vals in vals_list:
            if 'ff_transfer_warehouse_id' in vals:
                self._ff_validate_transfer_warehouse(vals['ff_transfer_warehouse_id'])
        users = super().create(vals_list)
        users._ff_validate_transfer_warehouses()
        if self.env.registry.ready:
            companies = users._transfer_notification_companies()
            if companies:
                self.env['ff.stock.transfer.request']._sync_transfer_assignment_changes(companies.ids)
        return users

    @api.model
    def _ff_validate_transfer_warehouse(self, warehouse_id):
        warehouse = self.env['stock.warehouse'].sudo().browse(warehouse_id).exists()
        if warehouse_id and (not warehouse or not warehouse.active or warehouse.company_id != self.env.company):
            raise ValidationError(_('Select an active warehouse in the current company.'))

    def write(self, vals):
        assignment_keys = {'ff_transfer_warehouse_id', 'ff_transfer_warehouse_ids'}
        if assignment_keys.intersection(vals):
            if not self.env.su and not self.env.user.has_group('base.group_erp_manager'):
                raise AccessError(_('Only an administrator can change the request warehouse.'))
        if 'ff_transfer_warehouse_id' in vals:
            self._ff_validate_transfer_warehouse(vals['ff_transfer_warehouse_id'])
        if 'property_warehouse_id' in vals and not self.env.su:
            roles = ('user', 'manager')
            if (any(self.env.user.has_group('ff_stock_transfer_request.group_transfer_request_' + role) for role in roles)
                    and not self.env.user.has_group('base.group_erp_manager')):
                raise AccessError(_('Only an administrator can change the assigned warehouse.'))
        watched = bool({'ff_transfer_warehouse_id', 'ff_transfer_warehouse_ids', 'property_warehouse_id', 'group_ids', 'company_ids', 'company_id', 'active', 'lang', 'role'}.intersection(vals))
        ready = self.env.registry.ready and watched
        companies = self._transfer_notification_companies() if ready else self.env['res.company']
        result = super().write(vals)
        if {'ff_transfer_warehouse_ids', 'company_ids'}.intersection(vals):
            self._ff_validate_transfer_warehouses()
        if {'property_warehouse_id', 'ff_transfer_warehouse_id', 'ff_transfer_warehouse_ids'}.intersection(vals):
            # Odoo 20 caches both individual read decisions and the evaluated
            # permission domain. A warehouse reassignment changes the latter
            # even though the user's groups and company selection are unchanged.
            self.env.transaction.invalidate_access_cache()
            self.env.transaction.invalidate_ormcache('default')
        if ready:
            companies |= self._transfer_notification_companies()
            if companies:
                self.env['ff.stock.transfer.request']._sync_transfer_assignment_changes(companies.ids)
        return result


class ResGroups(models.Model):
    _inherit = 'res.groups'

    def _transfer_related_groups(self):
        groups = self.env['res.groups']
        for role in ('user', 'manager'):
            group = self.env.ref('ff_stock_transfer_request.group_transfer_request_' + role, raise_if_not_found=False)
            if group:
                groups |= group
        return bool(groups & (self.sudo() | self.sudo().all_implied_ids))

    def write(self, vals):
        watched = self.env.registry.ready and bool({'user_ids', 'all_user_ids', 'implied_ids'}.intersection(vals))
        related = watched and self._transfer_related_groups()
        result = super().write(vals)
        if watched and (related or self._transfer_related_groups()):
            self.env['ff.stock.transfer.request']._sync_transfer_assignment_changes()
        return result


class PosConfig(models.Model):
    _inherit = 'pos.config'

    transfer_request_user_ids = fields.Many2many(
        'res.users',
        'ff_transfer_request_pos_user_rel',
        'pos_config_id',
        'user_id',
        string='Transfer Request Users',
        domain="[('company_ids', 'in', company_id)]",
        help='Users allowed to create branch requests and confirm receipts for this POS branch.',
    )
    transfer_request_receiver_ids = fields.Many2many(
        'res.users', 'ff_transfer_request_pos_receiver_rel', 'pos_config_id', 'user_id',
        string='Transfer Request Receivers',
        domain="[('company_ids', 'in', company_id)]",
        help='Users responsible for confirming deliveries at this POS branch.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            for vals in vals_list:
                if {'transfer_request_user_ids', 'transfer_request_receiver_ids'}.intersection(vals):
                    _check_assignment_editor(self.env)
        return super().create(vals_list)

    def write(self, vals):
        if {'transfer_request_user_ids', 'transfer_request_receiver_ids'}.intersection(vals):
            _check_assignment_editor(self.env)
        return super().write(vals)

    @api.constrains('transfer_request_user_ids', 'transfer_request_receiver_ids', 'company_id')
    def _check_transfer_assignment_companies(self):
        for pos in self.sudo():
            if any(pos.company_id not in user.company_ids
                   for user in pos.transfer_request_user_ids | pos.transfer_request_receiver_ids):
                raise ValidationError(_('Transfer assignees must belong to the company.'))


class StockWarehouse(models.Model):
    _inherit = 'stock.warehouse'

    ff_forecast_lock_version = fields.Integer(copy=False, readonly=True, groups='base.group_system')
    ff_forecast_enabled = fields.Boolean(string='Automatic Forecast Drafts')
    ff_forecast_user_id = fields.Many2one('res.users', string='Forecast Requester',
        domain="[('company_ids', 'in', company_id), ('active', '=', True)]",
        help='Assigned branch requester used to create forecast drafts.')

    transfer_request_officer_ids = fields.Many2many(
        'res.users', 'ff_transfer_request_warehouse_officer_rel', 'warehouse_id', 'user_id',
        string='Transfer Request Officers',
        domain="[('company_ids', 'in', company_id)]",
        help='Users allowed to review, ship, or decline requests sourced from this warehouse.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and any({'transfer_request_officer_ids', 'ff_forecast_enabled', 'ff_forecast_user_id'}.intersection(vals) for vals in vals_list):
            _check_assignment_editor(self.env)
        return super().create(vals_list)

    def write(self, vals):
        if {'transfer_request_officer_ids', 'ff_forecast_enabled', 'ff_forecast_user_id'}.intersection(vals):
            _check_assignment_editor(self.env)
        return super().write(vals)

    @api.constrains('transfer_request_officer_ids', 'company_id')
    def _check_transfer_officer_companies(self):
        for warehouse in self.sudo():
            if any(warehouse.company_id not in user.company_ids for user in warehouse.transfer_request_officer_ids):
                raise ValidationError(_('Transfer assignees must belong to the company.'))


class StockMove(models.Model):
    _inherit = 'stock.move'

    transfer_loss_request_id = fields.Many2one(
        'ff.stock.transfer.request', string='Transfer Loss Request', copy=False,
        readonly=True, index=True, ondelete='restrict', check_company=True,
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            if any(vals.get('transfer_loss_request_id') for vals in vals_list):
                raise AccessError(_('Transfer request links are controlled by the request workflow.'))
            vals_list = [dict(vals, transfer_loss_request_id=False) for vals in vals_list]
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su and 'transfer_loss_request_id' in vals:
            raise AccessError(_('Transfer request links are controlled by the request workflow.'))
        return super().write(vals)


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    transfer_request_id = fields.Many2one(
        'ff.stock.transfer.request', string='Transfer Request', copy=False,
        index=True, ondelete='set null', check_company=True,
    )
    transfer_request_stage = fields.Selection(
        [('ship', 'Shipment'), ('receive', 'Receipt'), ('return', 'Return'),
         ('settle_return', 'Discrepancy Return')],
        string='Request Operation', copy=False,
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and any(
            vals.get('transfer_request_id') or vals.get('transfer_request_stage') for vals in vals_list
        ):
            raise AccessError(_('Transfer request links are controlled by the request workflow.'))
        if not self.env.su:
            vals_list = [dict(vals, transfer_request_id=False, transfer_request_stage=False) for vals in vals_list]
        pickings = super().create(vals_list)
        for picking in pickings:
            picking._link_return_to_transfer_request()
        return pickings

    def write(self, vals):
        if not self.env.su and {'transfer_request_id', 'transfer_request_stage'}.intersection(vals):
            raise AccessError(_('Transfer request links are controlled by the request workflow.'))
        if not self.env.su and 'return_id' in vals:
            target = self.env['stock.picking'].sudo().browse(vals['return_id'])
            linked = self.sudo().filtered('transfer_request_id') | target.filtered('transfer_request_id')
            for request in linked.mapped('transfer_request_id').with_user(self.env.user):
                request._check_role('ff_stock_transfer_request.group_transfer_request_manager')
                request.check_access('read')
        result = super().write(vals)
        if 'return_id' in vals or 'transfer_request_id' in vals:
            self._link_return_to_transfer_request()
        return result

    def _link_return_to_transfer_request(self):
        for picking in self.filtered(lambda p: p.return_id.transfer_request_id and not p.transfer_request_id):
            if not self.env.su:
                request = picking.sudo().return_id.transfer_request_id.with_user(self.env.user)
                request._check_role('ff_stock_transfer_request.group_transfer_request_manager')
                request.check_access('read')
            picking.sudo().write({
                'transfer_request_id': picking.return_id.transfer_request_id.id,
                'transfer_request_stage': 'return',
            })
        return True

    def _check_native_transfer_access(self, return_only=False):
        if self.env.su:
            return
        for picking in self.sudo().filtered('transfer_request_id'):
            request = picking.transfer_request_id.with_user(self.env.user)
            request._check_role('ff_stock_transfer_request.group_transfer_request_manager')
            request.check_access('read')
            if return_only and picking.transfer_request_stage != 'return':
                raise AccessError(_('Validate request shipments and receipts through the request workflow.'))

    def action_return(self):
        self._check_native_transfer_access()
        return super().action_return()

    def action_exchange(self):
        if self.sudo().filtered('transfer_request_id'):
            raise UserError(_('Create a new transfer request for exchanges.'))
        return super().action_exchange()

    def button_validate(self):
        self._check_native_transfer_access(return_only=True)
        requests = self.sudo().filtered('transfer_request_id').mapped('transfer_request_id')
        for request in requests.sorted('id'):
            request._lock_request()
        result = super().button_validate()
        if self.filtered(lambda picking: picking.state == 'done') and requests:
            requests._refresh_state()
            # Workflow stock validations are already synchronized after their actor
            # and timestamps are set. Native manager returns need their own sync.
            native_returns = self.filtered(lambda picking: picking.state == 'done' and picking.transfer_request_stage == 'return')
            native_returns.sudo().transfer_request_id._sync_transfer_activities()
        return result


class StockTransferRequest(models.Model):
    _name = 'ff.stock.transfer.request'
    _description = 'Stock Transfer Request'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'request_date desc, id desc'
    _check_company_auto = True

    name = fields.Char('Request Reference', default='New', copy=False, readonly=True, tracking=True)
    company_id = fields.Many2one('res.company', string='Company', required=True, default=lambda self: self.env.company, tracking=True)
    user_id = fields.Many2one('res.users', string='Requesting User', required=True,
                              default=lambda self: self.env.user, readonly=True, tracking=True)
    # Legacy reference only: existing requests retain their historic POS.
    pos_config_id = fields.Many2one('pos.config', string='Legacy Point of Sale', readonly=True, copy=False)
    allowed_warehouse_ids = fields.Many2many('stock.warehouse', compute='_compute_allowed_warehouse_ids')
    warehouse_locked = fields.Boolean(compute='_compute_allowed_warehouse_ids')
    can_edit = fields.Boolean(compute='_compute_ui_permissions')
    can_submit = fields.Boolean(compute='_compute_ui_permissions')
    can_withdraw = fields.Boolean(compute='_compute_ui_permissions')
    preparation_started = fields.Boolean('Preparation Started', readonly=True, copy=False)
    can_ship = fields.Boolean(compute='_compute_ui_permissions')
    can_release_preparation = fields.Boolean(compute='_compute_ui_permissions')
    can_request_remaining = fields.Boolean(compute='_compute_ui_permissions')
    prepared_by = fields.Many2one('res.users', string='Prepared By', readonly=True, copy=False, tracking=True)
    prepared_at = fields.Datetime(readonly=True, copy=False)
    remaining_request_id = fields.Many2one('ff.stock.transfer.request', string='Remaining Quantity Request', readonly=True, copy=False)
    remaining_parent_id = fields.Many2one('ff.stock.transfer.request', readonly=True, copy=False, index=True)
    staffing_warning = fields.Boolean(compute='_compute_staffing_warning')
    can_receive = fields.Boolean(compute='_compute_ui_permissions')
    has_unshipped_qty = fields.Boolean(compute='_compute_ux_status')
    next_step = fields.Char(compute='_compute_ux_status')

    @api.depends('state', 'line_ids.remaining_to_ship', 'prepared_by', 'can_ship', 'can_receive', 'can_edit')
    @api.depends_context('uid', 'company', 'lang')
    def _compute_ux_status(self):
        for record in self:
            record.has_unshipped_qty = record.state in ('awaiting_receipt', 'partially_received', 'receipt_discrepancy', 'completed') and any(
                line.product_id.uom_id.compare(line.remaining_to_ship, 0) > 0 for line in record.line_ids if line.product_id)
            if record.can_edit:
                record.next_step = _('Add products and submit')
            elif record.can_ship:
                record.next_step = _('Prepare and confirm shipment')
            elif record.can_receive:
                record.next_step = _('Confirm actual receipt')
            elif record.state == 'submitted':
                record.next_step = _('Waiting for shipment')
            elif record.state in ('awaiting_receipt', 'partially_received'):
                record.next_step = _('Waiting for branch receipt')
            elif record.state == 'receipt_discrepancy':
                record.next_step = _('Receipt difference under review')
            elif record.state == 'completed' and record.has_unshipped_qty:
                record.next_step = _('Closed - some quantities not shipped')
            else:
                record.next_step = False
    can_settle = fields.Boolean(compute='_compute_ui_permissions')
    can_cancel = fields.Boolean(compute='_compute_ui_permissions')
    can_reorder = fields.Boolean(compute='_compute_ui_permissions')
    can_stop_reorder = fields.Boolean(compute='_compute_ui_permissions')
    source_choice_id = fields.Many2one(
        'ff.transfer.warehouse.choice', string='Source Warehouse',
        compute='_compute_source_choice', inverse='_inverse_source_choice',
        search='_search_source_choice',
    )

    @api.depends('source_warehouse_id')
    def _compute_source_choice(self):
        choices = self.env['ff.transfer.warehouse.choice']
        for record in self:
            record.source_choice_id = choices.browse(record.source_warehouse_id.id)

    def _inverse_source_choice(self):
        for record in self:
            record.source_warehouse_id = self.env['stock.warehouse'].browse(record.source_choice_id.id)

    @api.model
    def _search_source_choice(self, operator, value):
        if isinstance(value, str):
            choices = self.env['ff.transfer.warehouse.choice'].search([('name', operator, value)])
            return [('source_warehouse_id', 'in', choices.ids)]
        return [('source_warehouse_id', operator, value)]

    @api.model
    def _translate_source_choice(self, vals):
        vals = dict(vals)
        if 'source_choice_id' in vals:
            choice_id = vals.pop('source_choice_id')
            if choice_id:
                choice = self.env['ff.transfer.warehouse.choice'].browse(choice_id).exists()
                if not choice:
                    raise ValidationError(_('Select an active source warehouse.'))
                choice.check_access('read')
            if 'source_warehouse_id' in vals and vals['source_warehouse_id'] != choice_id:
                raise AccessError(_('Conflicting source warehouse selections.'))
            vals['source_warehouse_id'] = choice_id
        return vals

    source_warehouse_id = fields.Many2one('stock.warehouse', string='Source Warehouse', required=True,
                                          default=lambda self: self._default_source_warehouse(),
                                          tracking=True, check_company=True,
                                          domain="[('company_id', '=', company_id), ('id', '!=', destination_warehouse_id), ('active', '=', True)]")
    destination_warehouse_id = fields.Many2one('stock.warehouse', string='Destination Warehouse', required=True,
                                               default=lambda self: self._default_destination_warehouse(),
                                               tracking=True, check_company=True,
                                               help='Transfer request managers can choose any active warehouse in the request company. Other users are limited to their assigned request warehouses.',
                                               domain="[('id', 'in', allowed_warehouse_ids)]")
    request_date = fields.Datetime('Request Date', required=True, default=fields.Datetime.now, readonly=True)
    requested_delivery_date = fields.Date('Requested Delivery Date')
    state = fields.Selection([
        ('draft', 'Draft'), ('submitted', 'Submitted'), ('partially_shipped', 'Partially Shipped'),
        ('awaiting_receipt', 'Shipped / Awaiting Receipt'), ('partially_received', 'Partially Received'),
        ('receipt_discrepancy', 'Receipt Discrepancy Pending'),
        ('completed', 'Completed'), ('declined', 'Declined'), ('cancelled', 'Cancelled'),
    ], string='Status', default='draft', required=True, tracking=True, index=True)
    transit_location_id = fields.Many2one(
        'stock.location', string='Shipment Transit Location', readonly=True, copy=False, check_company=True,
    )
    decline_reason = fields.Text(string='Decline Reason', readonly=True, copy=False, tracking=True)
    transit_isolated = fields.Boolean(readonly=True, copy=False)
    loss_move_ids = fields.One2many('stock.move', 'transfer_loss_request_id', readonly=True, copy=False,
                                   string='Approved Inventory Losses')
    receipt_discrepancy_reason = fields.Text(string='Receipt Discrepancy', readonly=True, copy=False, tracking=True)
    receipt_confirmed = fields.Boolean(string='Receipt Confirmed', readonly=True, copy=False, tracking=True)
    line_ids = fields.One2many('ff.stock.transfer.request.line', 'request_id', string='Products', copy=True)
    shipment_line_ids = fields.One2many('ff.stock.transfer.request.line', 'request_id', string='Shipment Preparation', copy=False)
    picking_ids = fields.One2many('stock.picking', 'transfer_request_id', string='Stock Operations', readonly=True)
    outgoing_picking_ids = fields.One2many('stock.picking', 'transfer_request_id', domain=[('transfer_request_stage', '=', 'ship')],
                                           string='Shipments', readonly=True)
    incoming_picking_ids = fields.One2many('stock.picking', 'transfer_request_id', domain=[('transfer_request_stage', '=', 'receive')],
                                           string='Receipts', readonly=True)
    picking_count = fields.Integer(compute='_compute_picking_count')
    total_requested_qty = fields.Float(compute='_compute_totals', string='Requested Quantity')
    total_shipped_qty = fields.Float(compute='_compute_totals', string='Shipped Quantity')
    total_received_qty = fields.Float(compute='_compute_totals', string='Received Quantity')
    pending_ship_qty = fields.Float(compute='_compute_totals', string='Pending Shipment')
    pending_receipt_qty = fields.Float(compute='_compute_totals', string='Pending Receipt')
    has_discrepancy = fields.Boolean(compute='_compute_totals', string='Has Discrepancy')
    submitted_by = fields.Many2one('res.users', readonly=True, copy=False)
    submitted_at = fields.Datetime(readonly=True, copy=False)
    shipped_by = fields.Many2one('res.users', readonly=True, copy=False)
    shipped_at = fields.Datetime(readonly=True, copy=False)
    received_by = fields.Many2one('res.users', readonly=True, copy=False)
    received_at = fields.Datetime(readonly=True, copy=False)
    reorder_enabled = fields.Boolean(
        string='Automatic Reorder', default=False, copy=True,
        help='Create a new draft request automatically after the interval when this request is completed.',
    )
    reorder_interval_days = fields.Integer(
        string='Reorder Every (Days)', default=30, copy=True,
        help='Number of days between automatically generated reorder requests.',
    )
    next_reorder_date = fields.Date(string='Next Reorder Date', copy=True, readonly=True)
    reorder_parent_id = fields.Many2one(
        'ff.stock.transfer.request', string='Reordered From', copy=False, readonly=True,
        index=True, ondelete='set null',
    )
    reorder_child_ids = fields.One2many(
        'ff.stock.transfer.request', 'reorder_parent_id', string='Reorder Requests', readonly=True,
    )

    @api.model
    def _assigned_warehouses(self, user, company):
        if not company or company not in user.sudo().company_ids:
            return self.env['stock.warehouse']
        return user.sudo().with_company(company)._ff_request_warehouses().filtered(
            lambda warehouse: warehouse.active and warehouse.company_id == company
        )

    @api.model
    def _assigned_warehouse(self, user, company):
        """Return the preferred assigned warehouse for legacy single-warehouse flows."""
        warehouses = self._assigned_warehouses(user, company)
        if not warehouses:
            return warehouses
        preferred = user.sudo().with_company(company)._ff_request_warehouse()
        return preferred if preferred in warehouses else warehouses[:1]

    @api.model
    def _allowed_branch_warehouses(self, company):
        if not company or (not self.env.su and company != self.env.company):
            return self.env['stock.warehouse']
        if self._is_manager():
            return self.env['stock.warehouse'].sudo().search([
                ('company_id', '=', company.id), ('active', '=', True)])
        return self._assigned_warehouses(self.env.user, company)

    @api.depends('company_id')
    @api.depends_context('uid', 'company')
    def _compute_allowed_warehouse_ids(self):
        for record in self:
            record.allowed_warehouse_ids = record._allowed_branch_warehouses(record.company_id)
            record.warehouse_locked = not self._is_manager()

    @api.model
    def default_get(self, fields_list):
        vals = super().default_get(fields_list)
        if 'destination_warehouse_id' in fields_list and not vals.get('destination_warehouse_id'):
            company = self.env['res.company'].browse(vals.get('company_id') or self.env.company.id)
            warehouses = self._allowed_branch_warehouses(company)
            if len(warehouses) == 1:
                vals['destination_warehouse_id'] = warehouses.id
        return vals

    @api.depends('state', 'user_id', 'destination_warehouse_id', 'source_warehouse_id',
                 'company_id', 'shipped_by', 'prepared_by', 'prepared_at', 'preparation_started', 'line_ids.prepared_ship_qty',
                 'remaining_request_id', 'reorder_enabled', 'picking_ids.state')
    @api.depends_context('uid', 'company')
    def _compute_ui_permissions(self):
        user = self.env.user
        manager = self._is_manager()
        prefix = 'ff_stock_transfer_request.group_transfer_request_'
        operational = manager or user.has_group(prefix + 'user')
        for record in self:
            allowed = self.env.su or (record.company_id in self.env.companies and (manager or record.company_id == self.env.company))
            assigned = record._assigned_warehouses(user, record.company_id)
            source = record.sudo().source_warehouse_id
            destination = record.sudo().destination_warehouse_id
            branch_access = operational and destination in assigned
            own = manager or (branch_access and record.user_id == user)
            can_create = manager or (operational and bool(assigned) and (not record.id or own))
            record.can_edit = allowed and can_create and record.state == 'draft'
            record.can_submit = record.can_edit
            record.can_withdraw = allowed and own and record.state == 'submitted' and record._is_unprepared_for_withdrawal()
            source_access = allowed and operational and (manager or source in assigned)
            record.can_ship = source_access and record.state == 'submitted'
            record.can_release_preparation = source_access and record.state == 'submitted' and bool(record.prepared_by)
            record.can_request_remaining = allowed and own and record.state == 'completed' and not record.remaining_request_id and any(line.remaining_to_ship > 0 for line in record.line_ids)
            record.can_receive = allowed and (manager or branch_access) and record.state in ('awaiting_receipt', 'partially_received', 'receipt_discrepancy')
            # Either warehouse involved may return the outstanding transit
            # quantity to the source. Inventory loss remains manager-only.
            record.can_settle = allowed and (manager or branch_access or source_access) and record.state == 'receipt_discrepancy'
            record.can_cancel = allowed and manager and record.state in ('draft', 'submitted') and not record.sudo().picking_ids.filtered(lambda p: p.state == 'done')
            record.can_reorder = allowed and own and record.state == 'completed'
            record.can_stop_reorder = allowed and own and record.reorder_enabled and record.state != 'draft'

    @api.model
    def action_open_requests(self, queue=None):
        self._check_role('ff_stock_transfer_request.group_transfer_request_user')
        action = self.env['ir.actions.act_window']._for_xml_id('ff_stock_transfer_request.action_transfer_request')
        context = {key: value for key, value in self.env.context.items()
                   if not key.startswith(('search_default_', 'ff_assigned_warehouse_', 'ff_is_source', 'ff_setup_missing'))}
        manager = self._is_manager()
        assigned = self._assigned_warehouses(self.env.user, self.env.company)
        preferred = self._assigned_warehouse(self.env.user, self.env.company)
        main = self.env.company.sudo().ff_transfer_request_main_warehouse_id
        is_source = bool(main and main in assigned)
        if queue == 'warehouse':
            # Record access already limits operational users to their warehouse.
            # The history menu must not silently hide completed requests.
            queue = 'all'
        queues = ('my_requests', 'awaiting_ship', 'awaiting_receipt', 'discrepancies', 'all')
        if queue and queue not in queues:
            raise UserError(_('Invalid request queue.'))
        if queue == 'discrepancies' and not manager:
            raise AccessError(_('You are not authorized to perform this request operation.'))
        if queue and queue != 'all':
            context['search_default_' + queue] = 1
        elif not queue:
            if manager:
                context['search_default_open'] = 1
            elif assigned:
                context['search_default_my_work'] = 1
        if manager:
            assigned = self.env['stock.warehouse'].sudo().search([
                ('company_id', 'in', self.env.companies.ids), ('active', '=', True),
            ])
        context['ff_assigned_warehouse_ids'] = assigned.ids
        if not manager:
            context['ff_assigned_warehouse_id'] = preferred.id
            context['ff_assigned_warehouse_ids'] = assigned.ids
            context['ff_is_source'] = is_source
            if not assigned:
                context['ff_setup_missing'] = True
                # Open a friendly configuration explanation, without giving access
                # to an empty or misleading operational form.
                return {
                    'type': 'ir.actions.client', 'tag': 'display_notification',
                    'params': {'title': _('Warehouse setup required'),
                               'message': _('Ask your administrator to assign your request warehouse and configure its supply source.'),
                               'type': 'warning', 'sticky': True},
                }
        action['context'] = context
        return action

    @api.model
    def _default_source_warehouse(self):
        return self._source_for_destination(self.env.company, self._default_destination_warehouse())

    @api.model
    def _default_destination_warehouse(self):
        warehouse = self._assigned_warehouse(self.env.user, self.env.company)
        return warehouse

    @api.model
    def _allowed_sources(self, company, destination):
        if not company or not destination:
            return self.env['stock.warehouse']
        route = self.env['ff.transfer.supply.route']._for_destination(company, destination)
        if route:
            return route.source_ids.filtered(lambda wh: wh.active and wh.company_id == company and wh != destination)
        main = company.sudo().ff_transfer_request_main_warehouse_id
        return main if main and main.active and main.company_id == company and main != destination else self.env['stock.warehouse']

    @api.model
    def _source_for_destination(self, company, destination):
        sources = self._allowed_sources(company, destination)
        route = self.env['ff.transfer.supply.route']._for_destination(company, destination)
        return (route.default_source_id if route and route.default_source_id in sources else sources[:1])

    allowed_source_choice_ids = fields.Many2many('ff.transfer.warehouse.choice', compute='_compute_allowed_source_choices')

    @api.depends('company_id', 'destination_warehouse_id')
    def _compute_allowed_source_choices(self):
        for record in self:
            sources = record._allowed_sources(record.company_id, record.sudo().destination_warehouse_id)
            record.allowed_source_choice_ids = self.env['ff.transfer.warehouse.choice'].browse(sources.ids)

    @api.model
    def _check_source_allowed(self, company, destination, source):
        if source not in self._allowed_sources(company, destination):
            raise ValidationError(_('Select an allowed supply warehouse for this destination. Configure supply routes or the company main source.'))

    @api.onchange('company_id', 'destination_warehouse_id')
    def _onchange_company_id_warehouse_domain(self):
        warehouses = self._allowed_branch_warehouses(self.company_id)
        if self.destination_warehouse_id not in warehouses:
            self.destination_warehouse_id = warehouses if len(warehouses) == 1 else False
        source = self.source_warehouse_id.sudo()
        if source not in self._allowed_sources(self.company_id, self.destination_warehouse_id.sudo()):
            self.source_warehouse_id = self._source_for_destination(self.company_id, self.destination_warehouse_id)

    @api.model_create_multi
    def create(self, vals_list):
        vals_list = [self._translate_source_choice(vals) for vals in vals_list]
        sequence = self.env['ir.sequence']
        for vals in vals_list:
            if not self.env.su:
                self._check_role('ff_stock_transfer_request.group_transfer_request_user')
                allowed = {'state', 'name', 'request_date', 'company_id', 'user_id',
                           'source_warehouse_id', 'destination_warehouse_id', 'line_ids',
                           'requested_delivery_date', 'reorder_enabled', 'reorder_interval_days',
                           'reorder_parent_id'}
                if (vals.get('state', 'draft') != 'draft' or set(vals) - allowed
                        or vals.get('user_id', self.env.uid) != self.env.uid):
                    raise AccessError(_('Only draft request details can be supplied when creating a request.'))
                if vals.get('reorder_parent_id'):
                    parent = self.browse(vals['reorder_parent_id'])
                    parent.check_access('read')
                    if parent.state != 'completed' or parent.user_id != self.env.user or parent.destination_warehouse_id.id != (vals.get('destination_warehouse_id') or self._default_destination_warehouse().id):
                        raise AccessError(_('Invalid reorder source request.'))
            vals.setdefault('reorder_parent_id', False)
            vals.setdefault('reorder_enabled', False)
            vals.setdefault('reorder_interval_days', 30)
            vals.setdefault('requested_delivery_date', False)
            vals.setdefault('line_ids', [])
            vals['shipment_line_ids'] = []
            vals['prepared_by'] = False
            vals['prepared_at'] = False
            vals['preparation_started'] = False
            vals['remaining_request_id'] = False
            if not self.env.su:
                vals['remaining_parent_id'] = False
            vals['pos_config_id'] = False
            vals['name'] = sequence.next_by_code('ff.stock.transfer.request') or 'New'
            vals.update({
                'state': 'draft', 'receipt_confirmed': False, 'receipt_discrepancy_reason': False,
                'decline_reason': False, 'submitted_by': False, 'submitted_at': False,
                'shipped_by': False, 'shipped_at': False, 'received_by': False, 'received_at': False,
                'next_reorder_date': False, 'transit_location_id': False, 'transit_isolated': False,
                'loss_move_ids': [],
                'request_date': fields.Datetime.now(), 'picking_ids': [], 'outgoing_picking_ids': [],
                'incoming_picking_ids': [], 'reorder_child_ids': [],
            })
            vals.setdefault('user_id', self.env.uid)
            vals.setdefault('company_id', self.env.company.id)
            if not self.env.su and (vals['company_id'] not in self.env.companies.ids or (not self._is_manager() and vals['company_id'] != self.env.company.id)):
                raise AccessError(_('The request company is not allowed.'))
            company = self.env['res.company'].browse(vals['company_id'])
            owner = self.env['res.users'].sudo().browse(vals['user_id']).exists()
            assigned = self._assigned_warehouses(owner, company)
            preferred = self._assigned_warehouse(owner, company)
            if not self._is_manager():
                if not assigned:
                    raise UserError(_('Assign a branch warehouse to your user before creating requests.'))
                if vals.get('destination_warehouse_id') and vals['destination_warehouse_id'] not in assigned.ids:
                    raise AccessError(_('You can only request stock for your assigned warehouse.'))
                vals.setdefault('destination_warehouse_id', preferred.id)
            elif not vals.get('destination_warehouse_id'):
                vals['destination_warehouse_id'] = preferred.id
            destination = self.env['stock.warehouse'].sudo().browse(vals.get('destination_warehouse_id')).exists()
            source = (self.env['stock.warehouse'].sudo().browse(vals['source_warehouse_id']).exists()
                      if vals.get('source_warehouse_id') else self._source_for_destination(company, destination))
            if not destination or not destination.active or destination.company_id != company:
                raise UserError(_('You can only request stock for your assigned warehouse.'))
            if not source or not source.active:
                raise ValidationError(_('Select an active source warehouse.'))
            if source == destination:
                raise ValidationError(_('Source and destination warehouses must be different.'))
            if source.company_id != company:
                raise ValidationError(_('Both warehouses must belong to the request company.'))
            self._check_source_allowed(company, destination, source)
            vals['source_warehouse_id'] = source.id
        records = super().create(vals_list)
        for record in records:
            record._check_warehouse_access('requester')
        return records

    def write(self, vals):
        vals = self._translate_source_choice(vals)
        if not self.env.su and 'shipment_line_ids' in vals:
            if set(vals) - {'shipment_line_ids'}:
                raise AccessError(_('Only shipment quantities can be edited during preparation.'))
            self.check_access('write')
            self._check_role('ff_stock_transfer_request.group_transfer_request_user')
            for record in self.sorted('id'):
                record._lock_request()
                record._check_warehouse_access('source')
                if record.state != 'submitted':
                    raise UserError(_('This request is not awaiting shipment.'))
                for command in vals['shipment_line_ids']:
                    if command[1] not in record.line_ids.ids:
                        raise AccessError(_('Only existing request lines can be changed.'))
                    if command[0] == Command.UPDATE:
                        if set(command[2]) - {'product_id', 'uom_id', 'requested_qty', 'prepared_ship_qty'}:
                            raise AccessError(_('Only shipment details can be edited during preparation.'))
                    elif command[0] != Command.DELETE:
                        raise AccessError(_('Only existing request lines can be changed.'))
            return super().write(vals)
        computed_fields = {
            'picking_count', 'total_requested_qty', 'total_shipped_qty', 'total_received_qty',
            'pending_ship_qty', 'pending_receipt_qty', 'has_discrepancy',
        }
        if set(vals) and set(vals) <= computed_fields:
            if not self.env.su:
                raise AccessError(_('Workflow and warehouse fields can only be changed by the request actions.'))
            return super().write(vals)
        if not self.env.su:
            allowed = {'line_ids', 'requested_delivery_date', 'reorder_enabled', 'reorder_interval_days', 'destination_warehouse_id', 'source_warehouse_id'}
            if set(vals) - allowed:
                raise AccessError(_('Workflow and warehouse fields can only be changed by the request actions.'))
            self.check_access('write')
            self._check_role('ff_stock_transfer_request.group_transfer_request_user')
            for record in self.sorted('id'):
                record._lock_request()
                if record.state != 'draft':
                    raise UserError(_('Only draft requests can be edited.'))
                if not record._is_manager() and record.user_id != self.env.user:
                    raise AccessError(_('Only the requesting user may edit this draft.'))
                record._check_warehouse_access('requester')
                if 'destination_warehouse_id' in vals:
                    destination = self.env['stock.warehouse'].sudo().browse(vals['destination_warehouse_id']).exists()
                    if not destination or destination not in record._allowed_branch_warehouses(record.company_id):
                        raise AccessError(_('You can only request stock for your assigned warehouse.'))
        if {'source_warehouse_id', 'destination_warehouse_id'} & set(vals):
            for record in self:
                if record.state != 'draft':
                    raise UserError(_('Only draft requests can be edited.'))
                source = self.env['stock.warehouse'].sudo().browse(vals.get('source_warehouse_id', record.source_warehouse_id.id)).exists()
                destination = self.env['stock.warehouse'].sudo().browse(vals.get('destination_warehouse_id', record.destination_warehouse_id.id)).exists()
                if not source or not destination or not source.active or not destination.active or source == destination:
                    raise ValidationError(_('Source and destination warehouses must be different.'))
                if source.company_id != record.company_id or destination.company_id != record.company_id:
                    raise ValidationError(_('Both warehouses must belong to the request company.'))
                record._check_source_allowed(record.company_id, destination, source)
        return super().write(vals)

    def _check_draft_edit(self):
        self.ensure_one()
        self._lock_request()
        if self.state != 'draft':
            raise UserError(_('Request lines can only be changed while the request is in draft.'))
        if not self.env.su:
            self.check_access('write')
            self._check_role('ff_stock_transfer_request.group_transfer_request_user')
            if not self._is_manager() and self.user_id != self.env.user:
                raise AccessError(_('Only the requesting user may edit this draft.'))
            self._check_warehouse_access('requester')

    def _lock_request(self):
        self.ensure_one()
        self.check_access('read')
        self.flush_recordset(['state', 'receipt_confirmed'])
        self.env.cr.execute("SELECT id FROM ff_stock_transfer_request WHERE id = %s FOR UPDATE", (self.id,))
        self.invalidate_recordset()

    def unlink(self):
        self.check_access('unlink')
        for record in self.sorted('id'):
            record._lock_request()
            record._check_draft_edit()
            if record.state != 'draft' or record.sudo().picking_ids or record.sudo().reorder_child_ids:
                raise UserError(_('Only unused draft requests can be deleted.'))
        return super().unlink()

    @api.depends('picking_ids')
    def _compute_picking_count(self):
        for record in self:
            record.picking_count = len(record.picking_ids)

    def _done_moves_with_sign(self):
        self.ensure_one()
        for move in self.sudo().picking_ids.move_ids.filtered(lambda item: item.state == 'done'):
            original = move
            sign = 1
            seen = set()
            while original.origin_returned_move_id and original.id not in seen:
                seen.add(original.id)
                original = original.origin_returned_move_id
                sign = -sign
            stage = original.picking_id.transfer_request_stage
            if original.picking_id.transfer_request_id.id != self.id or stage not in ('ship', 'receive', 'settle_return'):
                # Historical return without a provable native origin is not guessed.
                continue
            yield move, stage, sign
        for move in self.sudo().loss_move_ids.filtered(lambda item: item.state == 'done'):
            yield move, 'loss', 1

    def _done_quantities(self):
        self.ensure_one()
        totals = {stage: defaultdict(float) for stage in ('ship', 'receive', 'settle_return', 'loss')}
        for move, stage, sign in self._done_moves_with_sign():
            totals[stage][move.product_id.id] += sign * move.uom_id._compute_quantity(
                move.quantity, move.product_id.uom_id, round=False)
        return totals

    def _outstanding_lots(self):
        self.ensure_one()
        totals = defaultdict(float)
        for move, stage, sign in self._done_moves_with_sign():
            if move.product_id.tracking not in ('lot', 'serial'):
                continue
            for ml in move.move_line_ids:
                if ml.lot_id:
                    totals[(move.product_id.id, ml.lot_id.id)] += (
                        sign * (1 if stage == 'ship' else -1) *
                        ml.uom_id._compute_quantity(ml.quantity, move.product_id.uom_id, round=False)
                    )
        return {key: qty for key, qty in totals.items() if qty > 0}

    def _pending_by_product(self):
        self.ensure_one()
        totals = self._done_quantities()
        return {line.product_id.id: max(
            totals['ship'].get(line.product_id.id, 0.0)
            - totals['receive'].get(line.product_id.id, 0.0)
            - totals['settle_return'].get(line.product_id.id, 0.0)
            - totals['loss'].get(line.product_id.id, 0.0), 0.0
        ) for line in self.line_ids}

    def _done_qty_by_product(self, stage):
        return self._done_quantities().get(stage, {})

    @api.depends('state', 'receipt_confirmed', 'line_ids.requested_qty', 'line_ids.product_id', 'line_ids.uom_id',
                 'picking_ids.state', 'picking_ids.transfer_request_stage',
                 'picking_ids.move_ids.quantity', 'picking_ids.move_ids.state',
                 'picking_ids.move_ids.product_id', 'picking_ids.move_ids.origin_returned_move_id',
                 'loss_move_ids.state', 'loss_move_ids.quantity', 'loss_move_ids.product_id')
    def _compute_totals(self):
        for record in self:
            totals = record._done_quantities() if record.id else {}
            shipped, received = totals.get('ship', {}), totals.get('receive', {})
            requested = shipped_total = received_total = pending_ship = pending_receipt = 0.0
            discrepancy = False
            for line in record.line_ids:
                if not line.product_id or not line.uom_id:
                    continue
                qty = line.uom_id._compute_quantity(line.requested_qty, line.product_id.uom_id)
                sent = shipped.get(line.product_id.id, 0.0)
                got = received.get(line.product_id.id, 0.0)
                requested += qty
                shipped_total += sent
                received_total += got
                pending_ship += max(qty - sent, 0.0)
                returned = totals.get('settle_return', {}).get(line.product_id.id, 0.0)
                lost = totals.get('loss', {}).get(line.product_id.id, 0.0)
                pending_receipt += max(sent - got - returned - lost, 0.0)
                discrepancy |= got + returned + lost > sent or sent > qty or got < 0 or sent < 0 or bool(returned or lost)
                if record.state in ('awaiting_receipt', 'partially_received', 'receipt_discrepancy', 'completed'):
                    discrepancy |= sent < qty
            record.total_requested_qty = requested
            record.total_shipped_qty = shipped_total
            record.total_received_qty = received_total
            record.pending_ship_qty = pending_ship
            record.pending_receipt_qty = pending_receipt
            record.has_discrepancy = discrepancy or bool(pending_receipt and record.receipt_confirmed)

    @api.constrains('source_warehouse_id', 'destination_warehouse_id', 'company_id')
    def _check_warehouses(self):
        for record in self.sudo():
            if record.source_warehouse_id == record.destination_warehouse_id:
                raise ValidationError(_('Source and destination warehouses must be different.'))
            if record.source_warehouse_id.company_id != record.company_id or record.destination_warehouse_id.company_id != record.company_id:
                raise ValidationError(_('Both warehouses must belong to the request company.'))

    def _is_manager(self):
        return self.env.su or self.env.user.has_group('ff_stock_transfer_request.group_transfer_request_manager')

    def _check_role(self, group_xmlid):
        if not (self._is_manager() or self.env.user.has_group(group_xmlid)):
            raise AccessError(_('You are not authorized to perform this request operation.'))

    def _check_warehouse_access(self, role):
        self.ensure_one()
        self.check_access('read')
        if not self.env.su and self.company_id not in self.env.companies:
            raise AccessError(_('The request company is not allowed.'))
        if self._is_manager():
            return True
        if self.company_id != self.env.company:
            raise AccessError(_('Switch to the request company before performing this operation.'))
        self._check_role('ff_stock_transfer_request.group_transfer_request_user')
        assigned = self._assigned_warehouses(self.env.user, self.company_id)
        if role in ('requester', 'receiver', 'destination'):
            permitted = self.destination_warehouse_id in assigned
        else:
            permitted = self.source_warehouse_id in assigned
        if permitted:
            return True
        raise AccessError(_('You are not authorized to operate this warehouse.'))

    def _eligible_transfer_users(self, users):
        self.ensure_one()
        company = self.company_id
        return users.sudo().filtered(lambda user: user.active and company in user.company_ids
            and self.with_user(user).with_company(company).has_access('read'))

    def _transfer_managers(self):
        self.ensure_one()
        group = self.env.ref('ff_stock_transfer_request.group_transfer_request_manager')
        users = self.env['res.users'].sudo().search([
            ('active', '=', True), ('company_ids', 'in', [self.company_id.id]),
            ('all_group_ids', 'in', [group.id])])
        return self._eligible_transfer_users(users)

    def _notify_transfer(self, users, event, reason=None):
        """Localized informational messages, separate from actionable activities."""
        self.ensure_one()
        recipients = self._eligible_transfer_users(users).filtered(lambda user: user.id != self.env.uid)
        for user in recipients:
            record = self.sudo().with_context(lang=user.lang or self.env.lang)
            if event == 'declined':
                subject = record.env._('Stock transfer request declined')
                body = record.env._('Request %s was declined. Reason: %s', record.name, reason or '')
            elif event == 'shipped':
                subject = record.env._('Stock transfer shipped')
                body = (record.env._('Request %s was shipped. Some requested quantities were not shipped; check the request details.', record.name)
                        if record.has_unshipped_qty else record.env._('Request %s was shipped in full. Awaiting branch receipt.', record.name))
            elif event == 'discrepancy':
                subject = record.env._('Stock transfer receipt discrepancy')
                body = record.env._('Request %s has a receipt discrepancy. Reason: %s', record.name, reason or '')
            elif event == 'completed':
                subject = record.env._('Stock transfer completed')
                body = (record.env._('Request %s is closed. Some originally requested quantities were not shipped.', record.name)
                        if record.has_unshipped_qty else record.env._('Request %s has been received and closed.', record.name))
            elif event == 'settled':
                subject = record.env._('Stock transfer discrepancy settled')
                body = record.env._('A settlement was recorded for request %s. Review the remaining balance and status.', record.name)
            elif event == 'cancelled':
                subject = record.env._('Stock transfer cancelled')
                body = record.env._('Request %s was cancelled.', record.name)
            else:
                raise ValueError('Unknown transfer notification event')
            record.message_notify(subject=subject, body=body, partner_ids=user.partner_id.ids)

    def _workflow_activity(self, kind):
        return 'ff_stock_transfer_request.activity_transfer_' + kind

    def _workflow_activity_summary(self, kind, user, fallback=False):
        self.ensure_one()
        record = self.with_context(lang=user.lang or self.env.lang)
        branch = record.destination_warehouse_id.display_name
        if kind == 'ship':
            if fallback:
                return record.env._('No warehouse shipper assigned: assign staff or prepare %s (%s)', record.name, branch)
            return record.env._('Prepare shipment %s (%s)', record.name, branch)
        if kind == 'receive':
            if fallback:
                return record.env._('No branch receiver assigned: assign staff or receive %s (%s)', record.name, branch)
            if record.state == 'receipt_discrepancy':
                return record.env._('Confirm remaining receipt %s (%s)', record.name, branch)
            if record.has_unshipped_qty:
                return record.env._('Receive partial shipment %s (%s)', record.name, branch)
            return record.env._('Receive shipment %s (%s)', record.name, branch)
        if kind == 'discrepancy':
            return record.env._('Review receipt difference %s (%s)', record.name, branch)
        if kind == 'staffing':
            return record.env._('Assign eligible warehouse staff for %s (%s)', record.name, branch)
        if kind == 'overdue':
            return record.env._('Review overdue request %s (%s)', record.name, branch)
        return record.env._('Review draft reorder %s (%s)', record.name, branch)

    def _sync_transfer_activities(self):
        """Reconcile dedicated activities, without touching manual activities."""
        for record in self.sudo().with_context(active_test=True, mail_activity_automation_skip=False):
            managers = record._transfer_managers()
            recipients = {}
            fallback = set()
            if record.state == 'submitted':
                officers = record._eligible_transfer_users(record._warehouse_officers())
                if record.prepared_by and record.prepared_by not in (officers | managers):
                    record.write({'prepared_by': False, 'prepared_at': False, 'preparation_started': True})
                recipients['ship'] = officers or managers
                if not officers:
                    fallback.add('ship')
            elif record.state in ('awaiting_receipt', 'partially_received', 'receipt_discrepancy'):
                receivers = record._eligible_transfer_users(record._warehouse_role_users(record.destination_warehouse_id, 'receiver'))
                if record.state == 'receipt_discrepancy':
                    # The source warehouse shipper must see an actionable
                    # follow-up when the destination reports a shortage.
                    discrepancy_reviewers = managers | record._eligible_transfer_users(record.shipped_by)
                    recipients['discrepancy'] = discrepancy_reviewers
                    # Managers already have a discrepancy review; don't give them a duplicate receipt task.
                    recipients['receive'] = receivers
                else:
                    recipients['receive'] = receivers or managers
                    if not receivers:
                        fallback.add('receive')
            elif record.state == 'draft' and record.reorder_parent_id:
                owners = record._eligible_transfer_users(record.user_id)
                recipients['reorder'] = owners or managers
            today = fields.Date.context_today(record)
            if record.state in ('submitted', 'awaiting_receipt', 'partially_received', 'receipt_discrepancy') and record.requested_delivery_date and record.requested_delivery_date < today:
                recipients['overdue'] = managers
            for kind in WORKFLOW_KINDS:
                xmlid = record._workflow_activity(kind)
                activities = record.activity_search([xmlid])
                users = recipients.get(kind, record.env['res.users'])
                if kind not in recipients:
                    if activities:
                        activities.action_feedback(feedback=_('Transfer workflow stage ended.'))
                    continue
                stale = activities.filtered(lambda a: a.user_id not in users)
                active = activities - stale
                stale.unlink()
                by_user = {}
                for activity in active:
                    if activity.user_id.id in by_user:
                        activity.unlink()
                    else:
                        by_user[activity.user_id.id] = activity
                for user in users:
                    localized = record.with_context(lang=user.lang or record.env.lang, tz=user.tz or 'UTC')
                    summary = localized._workflow_activity_summary(kind, user, kind in fallback)
                    note = localized.env._('Open request %s to review the next action.', record.name)
                    activity = by_user.get(user.id)
                    if activity:
                        updates = {}
                        if activity.summary != summary:
                            updates['summary'] = summary
                        # Retain original deadlines when no requested delivery date exists.
                        if record.requested_delivery_date and activity.date_deadline != record.requested_delivery_date:
                            updates['date_deadline'] = record.requested_delivery_date
                        if updates:
                            activity.write(updates)
                    else:
                        localized.activity_schedule(act_type_xmlid=xmlid, user_id=user.id,
                            summary=summary, note=note,
                            date_deadline=record.requested_delivery_date or fields.Date.context_today(localized))

    @api.model
    def _sync_transfer_assignment_changes(self, company_ids=None):
        """Repair open workflow and any orphaned/stale dedicated active activities."""
        model = self.sudo().with_context(active_test=True)
        if not all(model.env.ref(model._workflow_activity(kind), raise_if_not_found=False) for kind in WORKFLOW_KINDS):
            return
        types = model.env['mail.activity']._transfer_workflow_type_ids()
        stale_ids = model.env['mail.activity'].search([
            ('res_model', '=', self._name), ('automated', '=', True), ('activity_type_id', 'in', types),
        ]).mapped('res_id')
        domain = ['|', '|', ('state', 'in', ('submitted', 'awaiting_receipt', 'partially_received', 'receipt_discrepancy')),
                  '&', ('state', '=', 'draft'), ('reorder_parent_id', '!=', False), ('id', 'in', stale_ids)]
        if company_ids is not None:
            domain.append(('company_id', 'in', company_ids))
        for record in model.search(domain, order='id'):
            try:
                with self.env.cr.savepoint():
                    record._lock_request()
                    record._sync_transfer_activities()
            except Exception:
                _logger.exception('Transfer activity synchronization failed for %s', record.id)

    @api.model
    def _cron_sync_transfer_activities(self):
        self._sync_transfer_assignment_changes()

    @api.depends('state', 'source_warehouse_id', 'destination_warehouse_id', 'shipped_by')
    def _compute_staffing_warning(self):
        for record in self:
            record.staffing_warning = False
            if record.state == 'submitted':
                record.staffing_warning = not record._warehouse_officers()
            elif record.state in ('awaiting_receipt', 'partially_received', 'receipt_discrepancy'):
                record.staffing_warning = not record._warehouse_role_users(record.destination_warehouse_id, 'receiver')

    def _warehouse_role_users(self, warehouse, role):
        self.ensure_one()
        # Staffing checks need the warehouse identifier and active flag even
        # when the source is hidden from the requester. No stock data is read.
        warehouse = warehouse.sudo()
        group = self.env.ref('ff_stock_transfer_request.group_transfer_request_user')
        if not warehouse or not warehouse.active:
            return self.env['res.users']
        users = self.env['res.users'].sudo().with_company(self.company_id).search([
            ('active', '=', True), ('company_ids', 'in', [self.company_id.id]),
            ('all_group_ids', 'in', [group.id]),
        ])
        return users.filtered(lambda user: warehouse in self._assigned_warehouses(user, self.company_id)
                              and not user.has_group('ff_stock_transfer_request.group_transfer_request_manager'))

    def _warehouse_officers(self):
        self.ensure_one()
        return self._warehouse_role_users(self.source_warehouse_id, 'officer')

    def _check_lines(self):
        self.ensure_one()
        if not self.line_ids:
            raise ValidationError(_('Add at least one product before submitting the request.'))
        for line in self.line_ids:
            if not line.product_id or not line.product_id.is_storable:
                raise ValidationError(_('Only storable products can be transferred.'))
            if line.product_id.active is False:
                raise ValidationError(_('Archived products cannot be requested.'))
            if not line.uom_id._has_common_reference(line.product_id.uom_id):
                raise ValidationError(_('The unit of measure must be compatible with the product UoM.'))
            if not isfinite(line.requested_qty) or line.requested_qty <= 0:
                raise ValidationError(_('Requested quantities must be positive.'))

    def _duplicate_open_request_warning(self):
        self.ensure_one()
        self.check_access('read')
        products = self.line_ids.product_id
        if not products or not self.destination_warehouse_id:
            return ''
        # Query only records accessible to the current caller, in the exact
        # company and branch. Other users' private drafts are never included.
        open_requests = self.search([
            ('id', '!=', self.id), ('company_id', '=', self.company_id.id),
            ('destination_warehouse_id', '=', self.destination_warehouse_id.id),
            ('state', 'in', ('submitted', 'partially_shipped', 'awaiting_receipt', 'partially_received', 'receipt_discrepancy')),
            ('line_ids.product_id', 'in', products.ids),
        ])
        totals = defaultdict(lambda: [0.0, 0.0])
        for request in open_requests:
            for line in request.line_ids.filtered(lambda line: line.product_id in products):
                # Short shipments are final in this workflow: do not count
                # their unshipped remainder as an outstanding supply request.
                if request.state in ('submitted', 'partially_shipped'):
                    totals[line.product_id.id][0] += line.remaining_to_ship
                totals[line.product_id.id][1] += line.awaiting_receipt
        lines = []
        for product in products:
            unshipped, transit = totals[product.id]
            uom = product.uom_id
            if uom.compare(unshipped + transit, 0) > 0:
                lines.append(self.env._('%(product)s: awaiting shipment %(unshipped)s; in transit %(transit)s (%(unit)s).',
                    product=product.display_name, unshipped=uom.round(unshipped),
                    transit=uom.round(transit), unit=uom.display_name))
        return '\n'.join(lines)

    def _check_submit_ready(self):
        self.ensure_one()
        self._check_role('ff_stock_transfer_request.group_transfer_request_user')
        self._lock_request()
        if not self._is_manager() and self.user_id != self.env.user:
            raise AccessError(_('Only the requesting user may edit this draft.'))
        if self.state != 'draft':
            raise UserError(_('Only draft requests can be submitted.'))
        if not self.destination_warehouse_id.active:
            raise UserError(_('Select an active destination warehouse.'))
        self._check_warehouses()
        self._check_warehouse_access('requester')
        self._check_lines()
        if self.reorder_enabled and self.reorder_interval_days <= 0:
            raise ValidationError(_('The automatic reorder interval must be greater than zero.'))
        if not self.source_warehouse_id or not self.source_warehouse_id.active:
            raise UserError(_('Select an active source warehouse.'))
        self._check_source_allowed(self.company_id, self.sudo().destination_warehouse_id, self.sudo().source_warehouse_id)

    def action_submit(self):
        for record in self.sorted('id'):
            record._check_submit_ready()
            warning = record._duplicate_open_request_warning()
            if warning:
                if len(self) != 1:
                    raise UserError(self.env._('Submit requests individually when overlapping open requests exist.'))
                return {
                    'type': 'ir.actions.act_window', 'name': self.env._('Overlapping Stock Requests'),
                    'res_model': 'ff.stock.transfer.duplicate.wizard', 'view_mode': 'form', 'target': 'new',
                    'context': {'default_request_id': record.id, 'default_warning_text': warning},
                }
            record._submit_confirmed()
        return True

    def _submit_confirmed(self):
        for record in self.sorted('id'):
            record._check_submit_ready()
            record.message_post(body=_('Request submitted for warehouse preparation.'), subtype_xmlid='mail.mt_note')
            # Posting on a request requires write access. Request users only have
            # write access while the request is draft, so post before changing state.
            record.sudo().write({'state': 'submitted', 'submitted_by': self.env.uid, 'submitted_at': fields.Datetime.now()})
            record._sync_transfer_activities()
        return True

    def _is_unprepared_for_withdrawal(self):
        self.ensure_one()
        record = self.sudo()
        return not (record.preparation_started or record.prepared_by or record.prepared_at
                    or record.picking_ids or record.loss_move_ids
                    or any(record.line_ids.mapped('prepared_ship_qty')))

    def action_withdraw(self):
        self.ensure_one()
        self._check_role('ff_stock_transfer_request.group_transfer_request_user')
        self._lock_request()
        self._check_warehouse_access('requester')
        if not self._is_manager() and self.user_id != self.env.user:
            raise AccessError(_('Only the requesting user may edit this draft.'))
        if self.state != 'submitted' or not self._is_unprepared_for_withdrawal():
            raise UserError(self.env._('You can only withdraw a submitted request before warehouse preparation begins.'))
        self.sudo().write({'state': 'draft', 'submitted_by': False, 'submitted_at': False})
        self.sudo().message_post(body=self.env._('Request withdrawn to draft before preparation.'), subtype_xmlid='mail.mt_note')
        self._sync_transfer_activities()
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def action_decline(self, reason):
        """Close an unshipped request with an auditable reason."""
        self.ensure_one()
        self._check_role('ff_stock_transfer_request.group_transfer_request_user')
        self._check_warehouse_access('source')
        self._lock_request()
        if self.state != 'submitted':
            raise UserError(_('Only submitted requests can be declined.'))
        reason = (reason or '').strip()
        if not reason:
            raise ValidationError(_('A reason is required to decline a transfer request.'))
        if self.picking_ids.filtered(lambda picking: picking.state == 'done'):
            raise UserError(_('A request cannot be declined after a shipment has been completed.'))
        self.sudo().write({'state': 'declined', 'decline_reason': reason})
        self.sudo().message_post(body=_('Request declined. Reason: %s', reason), subtype_xmlid='mail.mt_note')
        self._sync_transfer_activities()
        self._notify_transfer(self.user_id, 'declined', reason)
        return True

    def action_open_decline_wizard(self):
        self.ensure_one()
        self._check_role('ff_stock_transfer_request.group_transfer_request_user')
        self._check_warehouse_access('source')
        if self.state != 'submitted':
            raise UserError(_('Only submitted requests can be declined.'))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Decline Transfer Request'),
            'res_model': 'ff.stock.transfer.decline.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_request_id': self.id},
        }

    def _transit_location(self):
        self.ensure_one()
        request = self.sudo()
        location = request.transit_location_id or request.company_id.ff_transfer_request_transit_location_id or request.company_id.internal_transit_location_id
        if not location or location.usage != 'transit' or location.company_id not in (request.company_id, self.env['res.company']):
            raise UserError(_('Configure a valid transit location before shipping requests.'))
        return location

    def _prepare_picking(self, stage, quantities, lot_quantities=None):
        self.ensure_one()
        request = self.sudo()
        transit = request._transit_location()
        if stage == 'ship':
            if not request.transit_location_id:
                # A dedicated child transit location isolates this shipment's stock,
                # without moving or modifying any existing stock quants.
                transit = self.env['stock.location'].sudo().with_company(request.company_id).create({
                    'name': request.name, 'location_id': transit.id,
                    'usage': 'transit', 'company_id': request.company_id.id,
                })
                request.write({'transit_location_id': transit.id, 'transit_isolated': True})
            picking_type = request.source_warehouse_id.out_type_id
            source, destination = request.source_warehouse_id.lot_stock_id, transit
        elif stage == 'settle_return':
            picking_type = request.source_warehouse_id.int_type_id
            source, destination = transit, request.source_warehouse_id.lot_stock_id
        else:
            picking_type = request.destination_warehouse_id.in_type_id
            source, destination = transit, request.destination_warehouse_id.lot_stock_id
        if not picking_type:
            raise UserError(_('The selected warehouse does not have a configured operation type.'))
        picking = self.env['stock.picking'].sudo().with_company(request.company_id).create({
            'picking_type_id': picking_type.id,
            'location_id': source.id,
            'location_dest_id': destination.id,
            'origin': request.name,
            'transfer_request_id': request.id,
            'transfer_request_stage': stage,
            'user_id': self.env.uid,
            'move_ids': [Command.create({
                'product_id': product.id,
                'product_uom_qty': qty,
                'uom_id': product.uom_id.id,
                'location_id': source.id,
                'location_dest_id': destination.id,
                'company_id': request.company_id.id,
                'picking_type_id': picking_type.id,
                'origin': request.name,
                'procure_method': 'make_to_stock',
                **({'move_orig_ids': [Command.set(request.outgoing_picking_ids.move_ids.filtered(
                    lambda move: move.state == 'done' and move.product_id == product).ids)]}
                   if stage in ('receive', 'settle_return') else {}),
            }) for product, qty in quantities.items() if qty > 0],
        })
        picking.action_confirm()
        picking.action_assign()
        if picking.location_id != source or picking.location_dest_id != destination:
            raise ValidationError(_('The transfer locations do not match the request.'))
        if lot_quantities:
            for move in picking.move_ids.filtered(lambda item: item.product_id.tracking in ('lot', 'serial')):
                selected = {lot_id: qty for (product_id, lot_id), qty in lot_quantities.items()
                            if product_id == move.product_id.id and qty > 0}
                move._do_unreserve()
                for lot_id, qty in selected.items():
                    lot = self.env['stock.lot'].sudo().browse(lot_id)
                    taken = move._update_reserved_quantity(qty, move.location_id, lot_id=lot, strict=False)
                    if move.product_id.uom_id.compare(taken, qty) != 0:
                        raise ValidationError(_('The selected lot or serial is no longer fully available.'))
                move._recompute_state()
                reserved = defaultdict(float)
                for ml in move.move_line_ids:
                    reserved[ml.lot_id.id] += ml.uom_id._compute_quantity(
                        ml.quantity, move.product_id.uom_id, round=False)
                if set(reserved) != set(selected) or any(
                    move.product_id.uom_id.compare(reserved[lot_id], qty) != 0
                    for lot_id, qty in selected.items()
                ):
                    raise ValidationError(_('Reserved lots or serials do not match the confirmed quantities.'))
        return picking

    def _source_available_qty(self, product):
        self.ensure_one()
        return max(self.env['stock.quant'].sudo()._get_available_quantity(
            product, self.sudo().source_warehouse_id.lot_stock_id, allow_negative=False), 0.0)

    def _check_shipment_preparation(self):
        self.ensure_one()
        self._check_role('ff_stock_transfer_request.group_transfer_request_user')
        self._lock_request()
        self._check_warehouse_access('source')
        if self.state != 'submitted':
            raise UserError(_('This request is not awaiting shipment.'))

    def _check_source_line_edit(self):
        self.ensure_one()
        self.check_access('write')
        self._check_shipment_preparation()
        if self.sudo().picking_ids or self.sudo().loss_move_ids:
            raise UserError(_('Request lines cannot be changed after stock operations have been created.'))

    def _claim_shipment_preparation(self):
        self._check_shipment_preparation()
        if self.prepared_by != self.env.user:
            self.sudo().write({'prepared_by': self.env.uid, 'prepared_at': fields.Datetime.now(), 'preparation_started': True})
            self._sync_transfer_activities()

    def action_release_preparation(self):
        self._check_shipment_preparation()
        self.sudo().write({'prepared_by': False, 'prepared_at': False, 'preparation_started': bool(self.preparation_started or self.prepared_by or self.prepared_at or any(self.sudo().line_ids.mapped('prepared_ship_qty')))})
        self._sync_transfer_activities()
        return True

    def action_refresh_available(self):
        self._check_shipment_preparation()
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def action_fill_prepared_shipment(self):
        self._claim_shipment_preparation()
        for line in self.line_ids:
            available = self._source_available_qty(line.product_id)
            requested = line.uom_id._compute_quantity(line.requested_qty, line.product_id.uom_id)
            line.write({'prepared_ship_qty': min(requested, available)})
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def action_ship_prepared(self):
        self._check_shipment_preparation()
        quantities = {line.product_id: line.prepared_ship_qty for line in self.line_ids}
        if any(qty > 0 and product.tracking in ('lot', 'serial') for product, qty in quantities.items()):
            self._claim_shipment_preparation()
            return self.action_prepare_ship()
        self._ship_quantities(quantities)
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def action_prepare_ship(self):
        self.ensure_one()
        self._check_role('ff_stock_transfer_request.group_transfer_request_user')
        if self.state != 'submitted':
            raise UserError(_('This request is not awaiting shipment.'))
        self._check_warehouse_access('source')
        return {
            'type': 'ir.actions.act_window', 'name': _('Prepare & Ship'),
            'res_model': 'ff.stock.transfer.ship.wizard', 'view_mode': 'form',
            'target': 'new', 'context': {'default_request_id': self.id},
        }

    def _validate_picking(self, picking):
        # A final request decision cannot generate an implicit backorder.
        for move in picking.move_ids:
            if move.uom_id.compare(move.quantity, move.product_uom_qty) != 0:
                raise ValidationError(_('The transfer could not reserve the full entered quantity.'))
            if move.product_id.tracking in ('lot', 'serial') and any(not ml.lot_id for ml in move.move_line_ids):
                raise ValidationError(_('The transfer requires reserved lot or serial numbers.'))
        picking.move_ids.picked = True
        picking.sudo().button_validate()
        if picking.state != 'done' or picking.backorder_ids.filtered(lambda item: item.state != 'cancel'):
            raise UserError(_('The transfer was not validated. Review stock availability and tracking details; no transfer was posted.'))

    def _ship_quantities(self, quantities, lot_quantities=None):
        self.ensure_one()
        self._check_role('ff_stock_transfer_request.group_transfer_request_user')
        self._check_warehouse_access('source')
        self._lock_request()
        if self.state != 'submitted':
            raise UserError(_('This request has already been processed for shipment.'))
        self._check_lines()
        request_products = set(self.line_ids.product_id)
        if set(quantities) - request_products:
            raise ValidationError(_('Only products on this request can be shipped.'))
        if any(not isfinite(qty) or qty < 0 for qty in quantities.values()):
            raise ValidationError(_('Shipment quantities cannot be negative.'))
        if not any(qty > 0 for qty in quantities.values()):
            raise ValidationError(_('Enter at least one positive shipment quantity.'))
        shipped = self._done_qty_by_product('ship')
        for product, qty in quantities.items():
            if product.tracking == 'serial' and qty != int(qty):
                raise ValidationError(_('Serial numbers require whole quantities.'))
            line = self.line_ids.filtered(lambda l: l.product_id == product)[:1]
            outstanding = line.uom_id._compute_quantity(line.requested_qty, product.uom_id) - shipped.get(product.id, 0.0)
            if product.uom_id.compare(qty, outstanding) > 0:
                raise ValidationError(_('Shipment quantity for %s exceeds the outstanding request quantity.', product.display_name))
            available_qty = self._source_available_qty(product)
            if product.uom_id.compare(qty, available_qty) > 0:
                raise ValidationError(_(
                    'Only %(available)s %(uom)s of %(product)s are available in the source warehouse. '
                    'You entered %(requested)s. Reduce the shipment quantity or replenish stock.',
                    available=float_repr(available_qty, precision_digits=6),
                    uom=product.uom_id.display_name,
                    product=product.display_name,
                    requested=float_repr(qty, precision_digits=6),
                ))
        if lot_quantities is not None:
            for (product_id, lot_id), qty in lot_quantities.items():
                product = self.env['product.product'].browse(product_id)
                lot = self.env['stock.lot'].sudo().browse(lot_id).exists()
                if (product not in quantities or product.tracking not in ('lot', 'serial')
                        or not lot or lot.product_id.id != product.id
                        or lot.company_id not in (self.company_id, self.env['res.company'])
                        or not isfinite(qty) or qty < 0 or (product.tracking == 'serial' and qty not in (0, 1))):
                    raise ValidationError(_('Invalid shipment lot or serial quantity.'))
            for product, qty in quantities.items():
                if product.tracking in ('lot', 'serial'):
                    selected = sum(amount for (pid, _lot), amount in lot_quantities.items() if pid == product.id)
                    if product.uom_id.compare(selected, qty) != 0:
                        raise ValidationError(_('Selected lots or serials must match the prepared shipment quantities.'))
        picking = self._prepare_picking('ship', quantities, lot_quantities)
        self._validate_picking(picking)
        self.sudo().write({'shipped_by': self.env.uid, 'shipped_at': fields.Datetime.now()})
        self._refresh_state()
        self.sudo().message_post(body=_('Stock shipment %s was validated.', picking.name), subtype_xmlid='mail.mt_note')
        self._sync_transfer_activities()
        # The native activity already notifies its assignees, including partial shipment status.
        receipt_users = self.sudo().activity_search([self._workflow_activity('receive')]).user_id
        self._notify_transfer(self.user_id - receipt_users, 'shipped')
        return picking

    def action_confirm_receipt(self):
        self.ensure_one()
        self._check_role('ff_stock_transfer_request.group_transfer_request_user')
        if self.state not in ('awaiting_receipt', 'partially_received', 'receipt_discrepancy'):
            raise UserError(_('There is no outstanding shipment to receive.'))
        self._check_warehouse_access('receiver')
        return {
            'type': 'ir.actions.act_window', 'name': _('Confirm Receipt'),
            'res_model': 'ff.stock.transfer.receive.wizard', 'view_mode': 'form',
            'target': 'new', 'views': [(self.env.ref('ff_stock_transfer_request.view_transfer_receive_wizard_form').id, 'form')],
            'context': {'default_request_id': self.id},
        }

    def _receive_quantities(self, quantities, discrepancy_reason=None, lot_quantities=None):
        self.ensure_one()
        self._check_role('ff_stock_transfer_request.group_transfer_request_user')
        self._check_warehouse_access('receiver')
        self._lock_request()
        if self.state not in ('awaiting_receipt', 'partially_received', 'receipt_discrepancy'):
            raise UserError(_('This request no longer has an open receipt to confirm.'))
        pending = self._pending_by_product()
        request_products = set(self.line_ids.product_id)
        if set(quantities) - request_products:
            raise ValidationError(_('Only products on this request can be received.'))
        has_discrepancy = False
        lot_quantities = lot_quantities or {}
        outstanding_lots = self._outstanding_lots()
        for (product_id, lot_id), qty in lot_quantities.items():
            if not isfinite(qty) or qty < 0 or (product_id, lot_id) not in outstanding_lots:
                raise ValidationError(_('Invalid lot or serial receipt quantity.'))
            product = self.env['product.product'].browse(product_id)
            if product.tracking == 'serial' and qty not in (0, 1):
                raise ValidationError(_('Serial numbers require whole quantities.'))
            if product.uom_id.compare(qty, outstanding_lots[(product_id, lot_id)]) > 0:
                raise ValidationError(_('The selected lot or serial exceeds the shipped quantity.'))
        for line in self.line_ids:
            product = line.product_id
            qty = quantities.get(product, 0.0)
            outstanding = pending.get(product.id, 0.0)
            if not isfinite(qty) or qty < 0:
                raise ValidationError(_('Receipt quantities cannot be negative.'))
            if product.tracking == 'serial' and qty != int(qty):
                raise ValidationError(_('Serial numbers require whole quantities.'))
            if product.uom_id.compare(qty, outstanding) > 0:
                raise ValidationError(_('Receipt quantity for %s exceeds the shipped quantity awaiting receipt.', product.display_name))
            has_discrepancy |= product.uom_id.compare(qty, outstanding) != 0
            if qty > 0:
                available = self.env['stock.quant'].sudo()._get_available_quantity(
                    product, self._transit_location(), allow_negative=False)
                if product.uom_id.compare(qty, available) > 0:
                    raise ValidationError(_('The received quantity exceeds available transit stock.'))
            if product.tracking in ('lot', 'serial'):
                selected_total = sum(amount for (pid, _lot), amount in lot_quantities.items() if pid == product.id)
                if product.uom_id.compare(selected_total, qty) != 0:
                    raise ValidationError(_('Select the actual lots or serial numbers for tracked products.'))
        discrepancy_reason = (discrepancy_reason or '').strip()
        if has_discrepancy and not discrepancy_reason:
            raise ValidationError(_('Add a reason when the received quantities differ from the shipment.'))
        positive_quantities = {product: qty for product, qty in quantities.items() if qty > 0}
        picking = self.env['stock.picking']
        if positive_quantities:
            picking = self._prepare_picking('receive', positive_quantities, lot_quantities)
            self._validate_picking(picking)
        self.sudo().write({
            'received_by': self.env.uid,
            'received_at': fields.Datetime.now(),
            'receipt_confirmed': True,
            'receipt_discrepancy_reason': discrepancy_reason or self.receipt_discrepancy_reason or False,
        })
        self._refresh_state()
        if picking:
            body = _('Stock receipt %s was validated.', picking.name)
        else:
            body = _('Receipt was confirmed with no quantities received.')
        if discrepancy_reason:
            body += ' ' + _('Discrepancy: %s', discrepancy_reason)
        self.sudo().message_post(body=body, subtype_xmlid='mail.mt_note')
        self._sync_transfer_activities()
        if self.state == 'receipt_discrepancy':
            self._notify_transfer(self.user_id | self.shipped_by, 'discrepancy', discrepancy_reason)
        else:
            self._notify_transfer(self.user_id | self.shipped_by, 'completed')
        return picking

    def action_open_settlement(self):
        self.ensure_one()
        self.check_access('read')
        self._check_role('ff_stock_transfer_request.group_transfer_request_user')
        self._check_discrepancy_warehouse_access()
        if self.state != 'receipt_discrepancy':
            raise UserError(_('Only open receipt discrepancies can be settled.'))
        return {
            'type': 'ir.actions.act_window', 'name': _('Settle Receipt Discrepancy'),
            'res_model': 'ff.stock.transfer.receive.wizard', 'view_mode': 'form',
            'target': 'new',
            'views': [(self.env.ref('ff_stock_transfer_request.view_transfer_settlement_wizard_form').id, 'form')],
            'context': {'default_request_id': self.id, 'default_resolution': 'return', 'default_settlement_mode': True},
        }

    def _settle_discrepancy(self, quantities, lot_quantities, resolution, reason):
        self.ensure_one()
        self._check_role('ff_stock_transfer_request.group_transfer_request_user')
        self._lock_request()
        self._check_discrepancy_warehouse_access()
        if self.state != 'receipt_discrepancy':
            raise UserError(_('Only open receipt discrepancies can be settled.'))
        if resolution not in ('return', 'loss'):
            raise ValidationError(_('Select a valid discrepancy resolution.'))
        if resolution == 'loss' and not self._is_manager():
            raise AccessError(_('Only a transfer manager can approve inventory loss.'))
        reason = (reason or '').strip()
        if not reason:
            raise ValidationError(_('A reason is required to settle a discrepancy.'))
        if not self.transit_isolated or not self.transit_location_id:
            raise UserError(_('Legacy shared transit stock must be reconciled before settlement.'))
        if set(quantities) - set(self.line_ids.product_id):
            raise ValidationError(_('Only products on this request can be received.'))
        pending = self._pending_by_product()
        outstanding_lots = self._outstanding_lots()
        for (product_id, lot_id), qty in lot_quantities.items():
            if (product_id, lot_id) not in outstanding_lots or not isfinite(qty) or qty < 0:
                raise ValidationError(_('Invalid lot or serial receipt quantity.'))
            product = self.env['product.product'].browse(product_id)
            if product.tracking == 'serial' and qty not in (0, 1):
                raise ValidationError(_('Serial numbers require whole quantities.'))
            if product.uom_id.compare(qty, outstanding_lots[(product_id, lot_id)]) > 0:
                raise ValidationError(_('The selected lot or serial exceeds the shipped quantity.'))
        for product, qty in quantities.items():
            if not isfinite(qty) or qty < 0 or product.uom_id.compare(qty, pending.get(product.id, 0)) > 0:
                raise ValidationError(_('Settlement quantity exceeds the outstanding discrepancy.'))
            if product.tracking in ('lot', 'serial'):
                selected = sum(amount for (pid, _lot), amount in lot_quantities.items() if pid == product.id)
                if product.uom_id.compare(selected, qty) != 0:
                    raise ValidationError(_('Select the actual lots or serial numbers for tracked products.'))
        positive = {product: qty for product, qty in quantities.items() if qty > 0}
        if not positive:
            raise ValidationError(_('Enter at least one positive settlement quantity.'))
        if resolution == 'return':
            picking = self._prepare_picking('settle_return', positive, lot_quantities)
            self._validate_picking(picking)
        else:
            self._post_transit_loss(positive, lot_quantities)
        self.sudo().message_post(
            body=_('Receipt discrepancy settled (%(method)s). Reason: %(reason)s',
                   method=_('Return to Source') if resolution == 'return' else _('Inventory Loss'),
                   reason=reason), subtype_xmlid='mail.mt_note')
        self._refresh_state()
        self._sync_transfer_activities()
        self._notify_transfer(self.user_id | self.shipped_by | self.received_by, 'settled')
        return True

    def _check_discrepancy_warehouse_access(self):
        """Allow operational users of either warehouse to return transit stock."""
        self.ensure_one()
        if self._is_manager():
            return self._check_warehouse_access('receiver')
        assigned = self._assigned_warehouses(self.env.user, self.company_id)
        if self.source_warehouse_id in assigned:
            return self._check_warehouse_access('officer')
        if self.destination_warehouse_id in assigned:
            return self._check_warehouse_access('receiver')
        raise AccessError(_('You are not authorized to operate this warehouse.'))

    def _post_transit_loss(self, quantities, lot_quantities):
        self.ensure_one()
        company = self.company_id
        source = self._transit_location()
        destination = company._ff_get_loss_location()
        loss_account = destination.valuation_account_id
        for product in quantities:
            product = product.sudo().with_company(company)
            valuation_account = product._get_product_accounts()['stock_valuation']
            if not valuation_account or not valuation_account.active or valuation_account == loss_account:
                raise ValidationError(self.env._('Configure a valid stock valuation account different from the transfer loss account.'))
            if product.valuation == 'real_time' and not company.sudo().account_stock_journal_id:
                raise ValidationError(self.env._('Configure the stock journal before recording a perpetual transfer loss.'))
        Move = self.env['stock.move'].sudo().with_company(company)
        for product, qty in quantities.items():
            move = Move.create({
                'product_id': product.id, 'product_uom_qty': qty, 'uom_id': product.uom_id.id,
                'location_id': source.id, 'location_dest_id': destination.id,
                'company_id': company.id, 'origin': self.name, 'is_scrap': True,
                'procure_method': 'make_to_stock', 'transfer_loss_request_id': self.id,
                'should_replenish_scrapped': False,
            })
            move._action_confirm(merge=False)
            if move.location_id != source or move.location_dest_id != destination:
                raise ValidationError(_('The inventory loss locations do not match the request.'))
            if product.tracking in ('lot', 'serial'):
                move._do_unreserve()
                for (product_id, lot_id), amount in lot_quantities.items():
                    if product_id != product.id or amount <= 0:
                        continue
                    lot = self.env['stock.lot'].sudo().browse(lot_id)
                    taken = move._update_reserved_quantity(amount, source, lot_id=lot, strict=False)
                    if product.uom_id.compare(taken, amount) != 0:
                        raise ValidationError(_('The selected lot or serial is not fully available in transit.'))
                reserved = defaultdict(float)
                for ml in move.move_line_ids:
                    reserved[ml.lot_id.id] += ml.quantity_product_uom
                selected = {lot_id: amount for (pid, lot_id), amount in lot_quantities.items()
                            if pid == product.id and amount > 0}
                if set(reserved) != set(selected) or any(product.uom_id.compare(reserved[k], q) != 0 for k, q in selected.items()):
                    raise ValidationError(_('Reserved lots or serials do not match the confirmed receipt.'))
            else:
                move._action_assign()
            if product.uom_id.compare(move.quantity, qty) != 0:
                raise ValidationError(_('The transfer could not reserve the full entered quantity.'))
            if any(ml.location_id != source or ml.location_dest_id != destination for ml in move.move_line_ids):
                raise ValidationError(_('The inventory loss locations do not match the request.'))
            move.action_scrap()
            if move.state != 'done':
                raise ValidationError(_('The inventory loss was not validated. No stock was posted.'))
            # The native stock_account engine creates the journal entry at its
            # normal valuation timing. Do not create a duplicate manual entry.
            if (move.product_id.valuation == 'real_time' and not move.company_currency_id.is_zero(move.value)
                    and (not move.account_move_id or move.account_move_id.state != 'posted')):
                raise ValidationError(self.env._('The transfer loss accounting entry was not posted. Check inventory valuation settings.'))

    def _refresh_state(self):
        for record in self.sudo():
            record._compute_totals()
            if record.receipt_confirmed:
                state = 'receipt_discrepancy' if any(line.product_id.uom_id.compare(line.awaiting_receipt, 0.0) > 0 for line in record.line_ids) else 'completed'
            elif record.total_received_qty:
                state = 'partially_received'
            elif record.total_shipped_qty:
                # A source-warehouse decision is final, including a short ship.
                # The branch receives what was actually shipped; the unshipped
                # remainder remains visible as a discrepancy on the request.
                state = 'awaiting_receipt'
            else:
                state = record.state
            record.sudo().state = state
            if state != 'completed' and record.next_reorder_date:
                record.sudo().next_reorder_date = False
            if state == 'completed' and record.reorder_enabled and not record.next_reorder_date:
                record.sudo().next_reorder_date = fields.Date.add(
                    fields.Date.context_today(record), days=record.reorder_interval_days or 30,
                )
        self.env['ff.stock.balance.report'].invalidate_model(flush=False)

    def action_cancel(self):
        for record in self.sorted('id'):
            record._lock_request()
            if not self._is_manager():
                raise AccessError(_('Only a warehouse manager can cancel a request.'))
            if record.state not in ('draft', 'submitted') or record.picking_ids.filtered(lambda p: p.state == 'done'):
                raise UserError(_('A request with completed stock operations cannot be cancelled.'))
            record.sudo().picking_ids.filtered(lambda p: p.state not in ('done', 'cancel')).action_cancel()
            record.sudo().write({'state': 'cancelled'})
            record.sudo().message_post(body=_('Request cancelled by an authorized manager.'), subtype_xmlid='mail.mt_note')
            record._sync_transfer_activities()
            record._notify_transfer(record.user_id | record._warehouse_officers(), 'cancelled')
        return True

    def _open_transfer_form(self):
        self.ensure_one()
        self.check_access('read')
        return {'type': 'ir.actions.act_window', 'name': _('Stock Transfer Request'),
                'res_model': self._name, 'res_id': self.id,
                'view_mode': 'form', 'views': [(False, 'form')], 'target': 'current'}

    def action_request_remaining(self):
        self.ensure_one()
        self._lock_request()
        self._check_role('ff_stock_transfer_request.group_transfer_request_user')
        if not self._is_manager():
            self._check_warehouse_access('requester')
            if self.user_id != self.env.user:
                raise AccessError(_('Only the requesting user may edit this draft.'))
        if self.state != 'completed':
            raise UserError(_('Only completed requests can be reordered.'))
        if self.remaining_request_id:
            self.remaining_request_id.check_access('read')
            return self.remaining_request_id._open_transfer_form()
        lines = [Command.create({'product_id': line.product_id.id, 'uom_id': line.product_id.uom_id.id,
                                 'requested_qty': line.remaining_to_ship})
                 for line in self.line_ids if line.product_id.uom_id.compare(line.remaining_to_ship, 0) > 0]
        if not lines:
            raise UserError(_('No unshipped quantities remain.'))
        vals = self._prepare_reorder_vals()
        vals.update({'line_ids': lines, 'reorder_parent_id': False, 'remaining_parent_id': self.id,
                     'user_id': self.env.uid})
        child = self.sudo().with_company(self.company_id).create(vals)
        self.sudo().write({'remaining_request_id': child.id})
        self.sudo().message_post(body=_('Remaining quantities requested in %s.', child.name), subtype_xmlid='mail.mt_note')
        return child.with_user(self.env.user)._open_transfer_form()

    def _prepare_reorder_vals(self):
        self.ensure_one()
        return {
            'company_id': self.company_id.id,
            'user_id': self.user_id.id,
            'destination_warehouse_id': self.destination_warehouse_id.id,
            'source_warehouse_id': self.source_warehouse_id.id,
            'reorder_enabled': False,
            'reorder_interval_days': self.reorder_interval_days,
            'reorder_parent_id': self.id,
            'line_ids': [Command.create({
                'product_id': line.product_id.id,
                'uom_id': line.uom_id.id,
                'requested_qty': line.requested_qty,
            }) for line in self.line_ids],
        }

    def action_reorder(self):
        self.ensure_one()
        self._check_role('ff_stock_transfer_request.group_transfer_request_user')
        self._lock_request()
        if not self._is_manager() and self.user_id != self.env.user:
            raise AccessError(_('Only the requesting user may edit this draft.'))
        if self.state != 'completed':
            raise UserError(_('Only completed requests can be reordered.'))
        if not self._is_manager():
            self._check_warehouse_access('requester')
        existing = self.search([
            ('reorder_parent_id', '=', self.id),
            ('state', 'not in', ('completed', 'cancelled', 'declined')),
        ], limit=1)
        if existing:
            return existing._open_transfer_form()
        request = self.sudo().with_company(self.company_id).create(self._prepare_reorder_vals())
        request.with_user(self.env.user).check_access('read')
        self.sudo().message_post(body=_('A reorder request %s was created.', request.name), subtype_xmlid='mail.mt_note')
        return request.with_user(self.env.user)._open_transfer_form()

    @api.model
    def _cron_create_forecast_drafts(self):
        """Create drafts for explicitly enabled branches under their assigned user."""
        warehouses = self.env['stock.warehouse'].sudo().search([
            ('active', '=', True), ('ff_forecast_enabled', '=', True),
        ])
        for warehouse in warehouses:
            try:
                with self.env.cr.savepoint():
                    company = warehouse.company_id
                    user = warehouse.ff_forecast_user_id
                    if (not user or not user.active or company not in user.company_ids
                            or warehouse not in self._assigned_warehouses(user, company)):
                        _logger.warning('Forecast skipped for warehouse %s: invalid requester', warehouse.id)
                        continue
                    request_model = self.with_context(allowed_company_ids=[company.id]).with_user(user).with_company(company)
                    request_model._check_role('ff_stock_transfer_request.group_transfer_request_user')
                    if not self._source_for_destination(company, warehouse):
                        continue
                    report = self.env['ff.stock.balance.report'].with_context(allowed_company_ids=[company.id]).with_user(user).with_company(company)
                    rows = report.search([
                        ('warehouse_id', '=', warehouse.id), ('company_id', '=', company.id),
                        ('suggested_qty', '>', 0),
                    ])
                    if rows:
                        rows.action_create_forecast_request()
            except (UserError, AccessError, ValidationError):
                _logger.exception('Forecast draft creation failed for warehouse %s', warehouse.id)
        return True

    @api.model
    def _cron_create_automatic_reorders(self):
        today = fields.Date.context_today(self)
        requests = self.sudo().search([
            ('state', '=', 'completed'),
            ('reorder_enabled', '=', True),
            ('reorder_interval_days', '>', 0),
            '|', ('next_reorder_date', '=', False), ('next_reorder_date', '<=', today),
        ])
        for request in requests:
            try:
                with self.env.cr.savepoint():
                    request._lock_request()
                    if not request.next_reorder_date:
                        request.write({'next_reorder_date': fields.Date.add(today, days=request.reorder_interval_days)})
                        continue
                    if request.next_reorder_date > today:
                        continue
                    if (not request.destination_warehouse_id.active or not request.user_id.active
                            or request.destination_warehouse_id not in request._assigned_warehouses(
                                request.user_id, request.company_id)):
                        continue
                    existing = self.sudo().search([
                        ('reorder_parent_id', '=', request.id),
                        ('state', 'not in', ('completed', 'cancelled', 'declined')),
                    ], limit=1)
                    if not existing:
                        child = self.sudo().with_company(request.company_id).create(request._prepare_reorder_vals())
                        child._sync_transfer_activities()
                        request.message_post(
                            body=_('Automatic reorder request %s was created.', child.name),
                            subtype_xmlid='mail.mt_note',
                        )
                    request.write({'next_reorder_date': fields.Date.add(today, days=request.reorder_interval_days)})
            except (UserError, AccessError, ValidationError):
                _logger.exception('Automatic transfer reorder failed for request %s', request.id)
        return True

    def action_stop_reorder(self):
        self.ensure_one()
        self._lock_request()
        self._check_role('ff_stock_transfer_request.group_transfer_request_user')
        if not self._is_manager() and self.user_id != self.env.user:
            raise AccessError(_('Only the requesting user may edit this draft.'))
        self._check_warehouse_access('requester')
        self.sudo().write({'reorder_enabled': False, 'next_reorder_date': False})
        self.sudo().message_post(body=_('Automatic reorder was stopped.'), subtype_xmlid='mail.mt_note')
        return True

    def action_print_transfer(self):
        self.ensure_one()
        self.check_access('read')
        return self.env.ref('ff_stock_transfer_request.action_report_transfer_statement').report_action(self)

    def action_view_pickings(self):
        self.ensure_one()
        self._check_role('ff_stock_transfer_request.group_transfer_request_manager')
        self.check_access('read')
        return {
            'type': 'ir.actions.act_window', 'name': _('Stock Operations'),
            'res_model': 'stock.picking', 'view_mode': 'list,form',
            'domain': [('transfer_request_id', '=', self.id)],
        }


class StockTransferRequestLine(models.Model):
    _name = 'ff.stock.transfer.request.line'
    _description = 'Stock Transfer Request Line'
    _check_company_auto = True

    request_id = fields.Many2one('ff.stock.transfer.request', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='request_id.company_id', store=True)
    product_id = fields.Many2one('product.product', string='Product', required=True, check_company=True,
                                 domain="[('is_storable', '=', True), ('active', '=', True)]")
    allowed_uom_ids = fields.Many2many('uom.uom', compute='_compute_allowed_uom_ids')
    uom_id = fields.Many2one('uom.uom', string='Product UoM', required=True, domain="[('id', 'in', allowed_uom_ids)]")
    requested_qty = fields.Float('Requested Quantity', required=True, digits='Product Unit')
    stock_uom_id = fields.Many2one(related='product_id.uom_id', string='Stock UoM', readonly=True)
    prepared_ship_qty = fields.Float('Quantity to Ship', default=0.0, copy=False, digits='Product Unit')
    requested_stock_qty = fields.Float('Requested in Stock Unit', compute='_compute_shipment_preparation', digits='Product Unit')
    source_available_qty = fields.Float('Available in Source', compute='_compute_shipment_preparation', digits='Product Unit')
    shipment_shortage_qty = fields.Float('Not Shipped', compute='_compute_shipment_preparation', digits='Product Unit')
    shipped_qty = fields.Float('Shipped Quantity', compute='_compute_quantities', store=False, digits='Product Unit')
    received_qty = fields.Float('Received Quantity', compute='_compute_quantities', store=False, digits='Product Unit')
    remaining_to_ship = fields.Float(compute='_compute_quantities', string='Remaining to Ship', digits='Product Unit')
    awaiting_receipt = fields.Float(compute='_compute_quantities', string='Awaiting Receipt', digits='Product Unit')
    settled_return_qty = fields.Float(compute='_compute_quantities', string='Returned to Source', digits='Product Unit')
    settled_loss_qty = fields.Float(compute='_compute_quantities', string='Approved Loss', digits='Product Unit')
    has_discrepancy = fields.Boolean(compute='_compute_quantities')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not self.env.su and set(vals) - {'request_id', 'product_id', 'uom_id', 'requested_qty'}:
                raise AccessError(_('Only draft request details can be supplied when creating a request.'))
            vals['prepared_ship_qty'] = 0.0
            vals.setdefault('request_id', self.env.context.get('default_request_id'))
        for request in self.env['ff.stock.transfer.request'].browse(
            sorted({vals['request_id'] for vals in vals_list if vals.get('request_id')})
        ):
            request._check_draft_edit()
        return super().create(vals_list)

    def unlink(self):
        for request in self.request_id.sorted('id'):
            if request.state == 'submitted' and not self.env.su:
                request._check_source_line_edit()
            else:
                request._check_draft_edit()
        if not self.env.su:
            for line in self.filtered(lambda item: item.request_id.state == 'submitted'):
                line.request_id.message_post(
                    body=_('Shipment preparation removed %(product)s (requested quantity: %(qty)s).',
                           product=line.product_id.display_name, qty=line.requested_qty),
                    subtype_xmlid='mail.mt_note',
                )
        return super().unlink()

    @api.constrains('request_id', 'product_id')
    def _check_unique_product(self):
        for line in self:
            duplicate = self.search_count([
                ('request_id', '=', line.request_id.id),
                ('product_id', '=', line.product_id.id),
                ('id', '!=', line.id),
            ])
            if duplicate:
                raise ValidationError(_('A product can only appear once on a transfer request.'))

    def write(self, vals):
        if self.env.su:
            return super().write(vals)
        if set(vals) - {'request_id', 'product_id', 'uom_id', 'requested_qty', 'prepared_ship_qty'}:
            raise AccessError(_('Workflow and warehouse fields can only be changed by the request actions.'))
        self.check_access('write')
        protected = {'request_id', 'product_id', 'uom_id', 'requested_qty'}
        changed_lines = self.browse()
        for request in self.request_id.sorted('id'):
            request._lock_request()
        for line in self:
            changed = any(
                line[field_name].id != value if field_name in {'request_id', 'product_id', 'uom_id'}
                else line[field_name] != value
                for field_name, value in vals.items() if field_name in protected
            )
            if not changed:
                continue
            request = line.request_id
            if request.state == 'submitted' and 'request_id' not in vals:
                request._check_source_line_edit()
                changed_lines |= line
            else:
                request._check_draft_edit()
                if vals.get('request_id'):
                    self.env['ff.stock.transfer.request'].browse(vals['request_id'])._check_draft_edit()
        if changed_lines:
            # A prepared quantity belongs to the previous product, unit and requested quantity.
            vals = dict(vals, prepared_ship_qty=0.0)
        elif 'prepared_ship_qty' in vals:
            if set(vals) - {'prepared_ship_qty'}:
                raise AccessError(_('Only shipment quantities can be edited during preparation.'))
            for request in self.request_id.sorted('id'):
                request._claim_shipment_preparation()
            for line in self:
                qty = vals['prepared_ship_qty']
                requested = line.uom_id._compute_quantity(line.requested_qty, line.product_id.uom_id)
                if not isfinite(qty) or qty < 0 or line.product_id.uom_id.compare(qty, requested) > 0:
                    raise ValidationError(_('Shipment quantity must be between zero and the requested quantity.'))
                if line.product_id.tracking == 'serial' and qty != int(qty):
                    raise ValidationError(_('Serial numbers require whole quantities.'))
        previous = {line.id: (line.product_id.display_name, line.requested_qty) for line in changed_lines}
        result = super().write(vals)
        for line in changed_lines:
            product, qty = previous[line.id]
            line.request_id.message_post(
                body=_('Shipment preparation changed %(product)s (%(qty)s) to %(new_product)s (%(new_qty)s). Prepared quantity was reset.',
                       product=product, qty=qty, new_product=line.product_id.display_name, new_qty=line.requested_qty),
                subtype_xmlid='mail.mt_note',
            )
        return result

    @api.depends('product_id', 'uom_id', 'requested_qty', 'prepared_ship_qty',
                 'request_id.state', 'request_id.source_warehouse_id', 'request_id.can_ship')
    @api.depends_context('uid', 'company')
    def _compute_shipment_preparation(self):
        available_cache = {}
        for line in self:
            requested = line.uom_id._compute_quantity(line.requested_qty, line.product_id.uom_id) if line.product_id and line.uom_id else 0.0
            line.requested_stock_qty = requested
            line.shipment_shortage_qty = max(requested - line.prepared_ship_qty, 0.0)
            line.source_available_qty = 0.0
            if line.product_id and line.request_id.can_ship:
                key = (line.request_id.source_warehouse_id.id, line.product_id.id)
                if key not in available_cache:
                    available_cache[key] = line.request_id._source_available_qty(line.product_id)
                line.source_available_qty = available_cache[key]

    @api.depends('product_id', 'product_id.uom_id', 'product_id.uom_ids', 'product_id.extra_uom_ids')
    def _compute_allowed_uom_ids(self):
        for line in self:
            line.allowed_uom_ids = line.product_id._get_available_uoms() if line.product_id else self.env['uom.uom']

    @api.onchange('product_id')
    def _onchange_product_id(self):
        for line in self:
            line.uom_id = line.product_id.uom_id

    @api.depends('requested_qty', 'product_id', 'uom_id', 'request_id.receipt_confirmed', 'request_id.picking_ids.state', 'request_id.picking_ids.move_ids.quantity',
                 'request_id.picking_ids.move_ids.state', 'request_id.loss_move_ids.state',
                 'request_id.loss_move_ids.quantity', 'request_id.loss_move_ids.product_id')
    def _compute_quantities(self):
        quantities = {request.id: request._done_quantities() for request in self.request_id if request.id}
        for line in self:
            totals = quantities.get(line.request_id.id, {})
            shipped = totals.get('ship', {}).get(line.product_id.id, 0.0)
            received = totals.get('receive', {}).get(line.product_id.id, 0.0)
            requested = line.uom_id._compute_quantity(line.requested_qty, line.product_id.uom_id) if line.product_id and line.uom_id else 0.0
            line.shipped_qty = shipped
            line.received_qty = received
            line.remaining_to_ship = max(requested - shipped, 0.0)
            returned = totals.get('settle_return', {}).get(line.product_id.id, 0.0)
            lost = totals.get('loss', {}).get(line.product_id.id, 0.0)
            line.settled_return_qty = returned
            line.settled_loss_qty = lost
            line.awaiting_receipt = max(shipped - received - returned - lost, 0.0)
            line.has_discrepancy = received + returned + lost > shipped or shipped > requested or bool(returned or lost) or (line.request_id.receipt_confirmed and received < shipped)

    _unique_request_product = models.Constraint('UNIQUE(request_id, product_id)', 'A product can only appear once on a transfer request.')

    @api.constrains('requested_qty', 'product_id', 'uom_id')
    def _check_line(self):
        for line in self:
            if not isfinite(line.requested_qty) or line.requested_qty <= 0:
                raise ValidationError(_('Requested quantity must be positive.'))
            if line.product_id:
                if not line.uom_id._has_common_reference(line.product_id.uom_id):
                    raise ValidationError(_('The unit of measure must be compatible with the product UoM.'))
