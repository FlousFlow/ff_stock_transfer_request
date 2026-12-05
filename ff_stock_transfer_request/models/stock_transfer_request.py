from collections import defaultdict
from math import isfinite
import logging

_logger = logging.getLogger(__name__)

from odoo import Command, api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.float_utils import float_compare, float_is_zero, float_repr


def _check_assignment_editor(env):
    if not env.su and not env.user.has_group('ff_stock_transfer_request.group_transfer_request_manager'):
        raise AccessError(_('Only transfer request managers can change transfer assignments.'))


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

    transfer_request_officer_ids = fields.Many2many(
        'res.users', 'ff_transfer_request_warehouse_officer_rel', 'warehouse_id', 'user_id',
        string='Transfer Request Officers',
        domain="[('company_ids', 'in', company_id)]",
        help='Users allowed to review, ship, or decline requests sourced from this warehouse.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and any('transfer_request_officer_ids' in vals for vals in vals_list):
            _check_assignment_editor(self.env)
        return super().create(vals_list)

    def write(self, vals):
        if 'transfer_request_officer_ids' in vals:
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
        return result


class IrUiMenu(models.Model):
    _inherit = 'ir.ui.menu'

    @api.model
    def _visible_menu_ids(self, debug=False):
        visible_ids = set(super()._visible_menu_ids(debug))
        user = self.env.user
        addon_groups = (
            'ff_stock_transfer_request.group_transfer_request_user',
            'ff_stock_transfer_request.group_transfer_request_officer',
            'ff_stock_transfer_request.group_transfer_request_receiver',
            'ff_stock_transfer_request.group_transfer_request_manager',
        )
        if not user.has_group('ff_stock_transfer_request.group_transfer_request_manager') and any(user.has_group(group) for group in addon_groups):
            transfer_menu = self.env.ref('stock.menu_stock_transfers', raise_if_not_found=False)
            if transfer_menu:
                visible_ids.difference_update(
                    self.sudo().search([('id', 'child_of', transfer_menu.id)]).ids
                )
        return frozenset(visible_ids)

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
    pos_config_id = fields.Many2one(
        'pos.config', string='Branch / Point of Sale', tracking=True,
        domain="[('id', 'in', allowed_pos_ids)]",
        help='The destination branch is derived from this point of sale.',
    )
    allowed_pos_ids = fields.Many2many('pos.config', compute='_compute_allowed_pos_ids', string='Allowed Branches')
    can_edit = fields.Boolean(compute='_compute_ui_permissions')
    can_submit = fields.Boolean(compute='_compute_ui_permissions')
    can_ship = fields.Boolean(compute='_compute_ui_permissions')
    can_receive = fields.Boolean(compute='_compute_ui_permissions')
    can_settle = fields.Boolean(compute='_compute_ui_permissions')
    can_cancel = fields.Boolean(compute='_compute_ui_permissions')
    can_reorder = fields.Boolean(compute='_compute_ui_permissions')
    can_stop_reorder = fields.Boolean(compute='_compute_ui_permissions')
    source_warehouse_id = fields.Many2one('stock.warehouse', string='Source Warehouse', required=True,
                                          default=lambda self: self._default_source_warehouse(),
                                          readonly=True, tracking=True, check_company=True)
    destination_warehouse_id = fields.Many2one('stock.warehouse', string='Destination Warehouse', required=True,
                                               default=lambda self: self._default_destination_warehouse(),
                                               tracking=True, check_company=True)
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
    def _allowed_branch_pos(self, company):
        if not company or (not self.env.su and company not in self.env.companies):
            return self.env['pos.config']
        domain = [('company_id', '=', company.id), ('active', '=', True),
                  ('warehouse_id', '!=', False)]
        if company.sudo().ff_transfer_request_main_warehouse_id:
            domain.append(('warehouse_id', '!=', company.sudo().ff_transfer_request_main_warehouse_id.id))
        if not self._is_manager():
            domain.append(('transfer_request_user_ids', 'in', [self.env.uid]))
        return self.env['pos.config'].sudo().search(domain)

    @api.depends('company_id')
    @api.depends_context('uid', 'company')
    def _compute_allowed_pos_ids(self):
        for record in self:
            record.allowed_pos_ids = record._allowed_branch_pos(record.company_id)

    @api.model
    def default_get(self, fields_list):
        vals = super().default_get(fields_list)
        if 'pos_config_id' in fields_list and not vals.get('pos_config_id'):
            company = self.env['res.company'].browse(vals.get('company_id') or self.env.company.id)
            positions = self._allowed_branch_pos(company)
            if len(positions) == 1:
                vals['pos_config_id'] = positions.id
                if 'destination_warehouse_id' in fields_list:
                    vals['destination_warehouse_id'] = positions.warehouse_id.id
        return vals

    @api.depends('state', 'user_id', 'pos_config_id', 'source_warehouse_id', 'company_id',
                 'shipped_by', 'reorder_enabled', 'picking_ids.state',
                 'pos_config_id.transfer_request_user_ids', 'pos_config_id.transfer_request_receiver_ids',
                 'source_warehouse_id.transfer_request_officer_ids')
    @api.depends_context('uid', 'company')
    def _compute_ui_permissions(self):
        user = self.env.user
        manager = self._is_manager()
        prefix = 'ff_stock_transfer_request.group_transfer_request_'
        requester = manager or user.has_group(prefix + 'user')
        officer = manager or user.has_group(prefix + 'officer')
        receiver = manager or user.has_group(prefix + 'receiver')
        for record in self:
            allowed = self.env.su or record.company_id in self.env.companies
            pos = record.sudo().pos_config_id
            source = record.sudo().source_warehouse_id
            own = manager or (requester and record.user_id == user and user in pos.transfer_request_user_ids)
            can_create = requester and (not record.id or own)
            record.can_edit = allowed and can_create and record.state == 'draft'
            record.can_submit = record.can_edit
            record.can_ship = allowed and officer and record.state == 'submitted' and (manager or user in source.transfer_request_officer_ids)
            record.can_receive = (allowed and receiver and record.state in ('awaiting_receipt', 'partially_received', 'receipt_discrepancy')
                                  and (manager or user in pos.transfer_request_receiver_ids) and (self.env.su or record.shipped_by != user))
            record.can_settle = allowed and manager and record.state == 'receipt_discrepancy'
            record.can_cancel = allowed and manager and record.state in ('draft', 'submitted') and not record.sudo().picking_ids.filtered(lambda p: p.state == 'done')
            record.can_reorder = allowed and own and record.state == 'completed'
            record.can_stop_reorder = allowed and own and record.reorder_enabled and record.state != 'draft'

    @api.model
    def action_open_requests(self):
        action = self.env['ir.actions.act_window']._for_xml_id('ff_stock_transfer_request.action_transfer_request')
        context = {key: value for key, value in self.env.context.items() if not key.startswith('search_default_')}
        prefix = 'ff_stock_transfer_request.group_transfer_request_'
        if self._is_manager():
            context['search_default_open'] = 1
        else:
            for role, filter_name in [('user', 'my_requests'), ('officer', 'awaiting_ship'), ('receiver', 'awaiting_receipt')]:
                if self.env.user.has_group(prefix + role):
                    context['search_default_' + filter_name] = 1
        action['context'] = context
        return action

    @api.model
    def _default_source_warehouse(self):
        return self.env.company.ff_transfer_request_main_warehouse_id

    @api.model
    def _default_destination_warehouse(self):
        warehouse = getattr(self.env.user, 'property_warehouse_id', self.env['stock.warehouse'])
        return warehouse if warehouse and warehouse.company_id == self.env.company else self.env['stock.warehouse']

    @api.onchange('pos_config_id')
    def _onchange_pos_config_id(self):
        self.destination_warehouse_id = self.pos_config_id.sudo().warehouse_id

    @api.onchange('company_id')
    def _onchange_company_id_pos_domain(self):
        self.source_warehouse_id = self.company_id.sudo().ff_transfer_request_main_warehouse_id
        if self.pos_config_id not in self._allowed_branch_pos(self.company_id):
            positions = self._allowed_branch_pos(self.company_id)
            self.pos_config_id = positions if len(positions) == 1 else False
        self.destination_warehouse_id = self.pos_config_id.sudo().warehouse_id

    @api.model_create_multi
    def create(self, vals_list):
        sequence = self.env['ir.sequence']
        for vals in vals_list:
            if not self.env.su:
                self._check_role('ff_stock_transfer_request.group_transfer_request_user')
                allowed = {'name', 'request_date', 'company_id', 'user_id', 'pos_config_id',
                           'source_warehouse_id', 'destination_warehouse_id', 'line_ids',
                           'requested_delivery_date', 'reorder_enabled', 'reorder_interval_days',
                           'reorder_parent_id'}
                if set(vals) - allowed or vals.get('user_id', self.env.uid) != self.env.uid:
                    raise AccessError(_('Only draft request details can be supplied when creating a request.'))
                if vals.get('reorder_parent_id'):
                    parent = self.browse(vals['reorder_parent_id'])
                    parent.check_access('read')
                    if parent.state != 'completed' or parent.user_id != self.env.user or parent.pos_config_id.id != vals.get('pos_config_id'):
                        raise AccessError(_('Invalid reorder source request.'))
            vals.setdefault('reorder_parent_id', False)
            vals.setdefault('reorder_enabled', False)
            vals.setdefault('reorder_interval_days', 30)
            vals.setdefault('requested_delivery_date', False)
            vals.setdefault('line_ids', [])
            if not vals.get('pos_config_id'):
                company = self.env['res.company'].browse(vals.get('company_id') or self.env.company.id)
                positions = self._allowed_branch_pos(company)
                if len(positions) == 1:
                    vals['pos_config_id'] = positions.id
            vals.setdefault('pos_config_id', False)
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
            if not self.env.su and vals['company_id'] not in self.env.companies.ids:
                raise AccessError(_('The request company is not allowed.'))
            company = self.env['res.company'].browse(vals['company_id'])
            source = self.with_company(company)._default_source_warehouse()
            if not source:
                raise UserError(_('Configure the main source warehouse for this company before creating requests.'))
            vals['source_warehouse_id'] = source.id
            if vals.get('pos_config_id'):
                pos = self.env['pos.config'].sudo().browse(vals['pos_config_id']).exists()
                if pos and pos.company_id.id == vals['company_id']:
                    vals['destination_warehouse_id'] = pos.warehouse_id.id
                else:
                    raise ValidationError(_('The selected point of sale must belong to the request company.'))
            else:
                raise UserError(_('Select a branch point of sale with a configured warehouse.'))
        records = super().create(vals_list)
        for record in records:
            if not record.pos_config_id or not record.destination_warehouse_id:
                raise UserError(_('Select a branch point of sale with a configured warehouse.'))
            if not record.pos_config_id.active or record.pos_config_id.company_id != record.company_id:
                raise ValidationError(_('The selected point of sale must belong to the request company.'))
            record._check_warehouse_access('requester')
        return records

    def write(self, vals):
        computed_fields = {
            'picking_count', 'total_requested_qty', 'total_shipped_qty', 'total_received_qty',
            'pending_ship_qty', 'pending_receipt_qty', 'has_discrepancy',
        }
        if set(vals) and set(vals) <= computed_fields:
            if not self.env.su:
                raise AccessError(_('Workflow and warehouse fields can only be changed by the request actions.'))
            return super().write(vals)
        if not self.env.su:
            allowed = {'line_ids', 'requested_delivery_date', 'reorder_enabled', 'reorder_interval_days', 'pos_config_id'}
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
                if 'pos_config_id' in vals:
                    pos = self.env['pos.config'].sudo().browse(vals['pos_config_id']).exists()
                    if not pos or not pos.active or pos.company_id != record.company_id:
                        raise ValidationError(_('A branch point of sale is required for transfer requests.'))
                    if not record._is_manager() and self.env.user not in pos.transfer_request_user_ids:
                        raise AccessError(_('You are not assigned to the selected point of sale.'))
            if 'pos_config_id' in vals and self:
                vals = dict(vals, destination_warehouse_id=pos.warehouse_id.id)
        if 'source_warehouse_id' in vals:
            for record in self:
                expected = record.company_id.ff_transfer_request_main_warehouse_id
                if vals['source_warehouse_id'] != expected.id:
                    raise AccessError(_('The source warehouse is controlled by the configured main warehouse.'))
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

    @api.depends('state', 'line_ids.requested_qty', 'line_ids.product_id', 'line_ids.uom_id',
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

    @api.constrains('source_warehouse_id', 'destination_warehouse_id', 'company_id', 'pos_config_id')
    def _check_warehouses(self):
        for record in self:
            if record.pos_config_id:
                if record.pos_config_id.company_id != record.company_id:
                    raise ValidationError(_('Select a point of sale belonging to the request company.'))
                if record.pos_config_id.warehouse_id != record.destination_warehouse_id:
                    raise ValidationError(_('The destination warehouse must match the selected point of sale.'))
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
        assigned = getattr(self.env.user, 'property_warehouse_id', self.env['stock.warehouse'])
        warehouse = self.destination_warehouse_id if role in ('requester', 'receiver', 'destination') else self.source_warehouse_id
        if role in ('requester', 'receiver') and self.sudo().pos_config_id:
            pos = self.sudo().pos_config_id
            allowed_users = pos.transfer_request_user_ids if role == 'requester' else pos.transfer_request_receiver_ids
            if pos.active and pos.company_id.id == self.company_id.id and self.env.user in allowed_users:
                return True
            raise AccessError(_('You are not assigned to this operation at the selected point of sale.'))
        if role == 'destination' and self.sudo().pos_config_id:
            pos = self.sudo().pos_config_id
            if self.env.user in (pos.transfer_request_user_ids | pos.transfer_request_receiver_ids):
                return True
            raise AccessError(_('You are not assigned to the selected point of sale.'))
        if role == 'destination' and not self.pos_config_id and assigned == warehouse:
            return True
        if role == 'source' and self.env.user in self.sudo().source_warehouse_id.transfer_request_officer_ids:
            return True
        if role == 'source':
            raise AccessError(_('You are not authorized to operate this warehouse.'))
        raise AccessError(_('You are not authorized to operate this warehouse.'))

    def _schedule_transfer_activity(self, users, summary, note):
        self.ensure_one()
        for user in users.filtered(lambda item: item.active and item.id != self.env.user.id):
            self.sudo().activity_schedule(
                act_type_xmlid='mail.mail_activity_data_todo',
                user_id=user.id,
                summary=summary,
                note=note,
            )

    def _warehouse_officers(self):
        self.ensure_one()
        return self.sudo().source_warehouse_id.transfer_request_officer_ids.filtered('active')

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

    def action_submit(self):
        for record in self.sorted('id'):
            record._check_role('ff_stock_transfer_request.group_transfer_request_user')
            record._lock_request()
            if not record._is_manager() and record.user_id != self.env.user:
                raise AccessError(_('Only the requesting user may edit this draft.'))
            if record.state != 'draft':
                raise UserError(_('Only draft requests can be submitted.'))
            if not record.pos_config_id:
                raise UserError(_('Select the destination branch point of sale before submitting this request.'))
            record._check_warehouse_access('requester')
            record._check_lines()
            if record.reorder_enabled and record.reorder_interval_days <= 0:
                raise ValidationError(_('The automatic reorder interval must be greater than zero.'))
            if not record.source_warehouse_id:
                raise UserError(_('Configure a main source warehouse in Inventory settings.'))
            record.message_post(body=_('Request submitted for warehouse preparation.'), subtype_xmlid='mail.mt_note')
            # Posting on a request requires write access. Request users only have
            # write access while the request is draft, so post before changing state.
            record.sudo().write({'state': 'submitted', 'submitted_by': self.env.uid, 'submitted_at': fields.Datetime.now()})
            record._schedule_transfer_activity(
                record._warehouse_officers(),
                _('Stock transfer request awaiting shipment'),
                _('Request %s is ready for warehouse review.', record.name),
            )
        return True

    def action_decline(self, reason):
        """Close an unshipped request with an auditable reason."""
        self.ensure_one()
        self._check_role('ff_stock_transfer_request.group_transfer_request_officer')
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
        self.sudo().activity_feedback(['mail.mail_activity_data_todo'], user_id=self.env.uid)
        self._schedule_transfer_activity(
            self.user_id,
            _('Stock transfer request declined'),
            _('Request %s was declined. Reason: %s', self.name, reason),
        )
        return True

    def action_open_decline_wizard(self):
        self.ensure_one()
        self._check_role('ff_stock_transfer_request.group_transfer_request_officer')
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
                        raise ValidationError(_('The selected lot or serial is not fully available in transit.'))
                move._recompute_state()
                reserved = defaultdict(float)
                for ml in move.move_line_ids:
                    reserved[ml.lot_id.id] += ml.uom_id._compute_quantity(
                        ml.quantity, move.product_id.uom_id, round=False)
                if set(reserved) != set(selected) or any(
                    move.product_id.uom_id.compare(reserved[lot_id], qty) != 0
                    for lot_id, qty in selected.items()
                ):
                    raise ValidationError(_('Reserved lots or serials do not match the confirmed receipt.'))
        return picking

    def action_prepare_ship(self):
        self.ensure_one()
        self._check_role('ff_stock_transfer_request.group_transfer_request_officer')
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

    def _ship_quantities(self, quantities):
        self.ensure_one()
        self._check_role('ff_stock_transfer_request.group_transfer_request_officer')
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
            available_qty = self.env['stock.quant'].sudo()._get_available_quantity(
                product,
                self.source_warehouse_id.lot_stock_id,
                allow_negative=False,
            )
            if product.uom_id.compare(qty, available_qty) > 0:
                raise ValidationError(_(
                    'Only %(available)s %(uom)s of %(product)s are available in the source warehouse. '
                    'You entered %(requested)s. Reduce the shipment quantity or replenish stock.',
                    available=float_repr(available_qty, precision_digits=6),
                    uom=product.uom_id.display_name,
                    product=product.display_name,
                    requested=float_repr(qty, precision_digits=6),
                ))
        picking = self._prepare_picking('ship', quantities)
        self._validate_picking(picking)
        self.sudo().write({'shipped_by': self.env.uid, 'shipped_at': fields.Datetime.now()})
        self._refresh_state()
        self.sudo().message_post(body=_('Stock shipment %s was validated.', picking.name), subtype_xmlid='mail.mt_note')
        self.sudo().activity_feedback(['mail.mail_activity_data_todo'], user_id=self.env.uid)
        self._schedule_transfer_activity(
            self.pos_config_id.transfer_request_receiver_ids,
            _('Stock transfer is ready for receipt'),
            _('Request %s has shipped %s. Confirm the quantities received.', self.name, picking.name),
        )
        return picking

    def action_confirm_receipt(self):
        self.ensure_one()
        self._check_role('ff_stock_transfer_request.group_transfer_request_receiver')
        self._check_receipt_separation()
        if self.state not in ('awaiting_receipt', 'partially_received', 'receipt_discrepancy'):
            raise UserError(_('There is no outstanding shipment to receive.'))
        self._check_warehouse_access('receiver')
        return {
            'type': 'ir.actions.act_window', 'name': _('Confirm Receipt'),
            'res_model': 'ff.stock.transfer.receive.wizard', 'view_mode': 'form',
            'target': 'new', 'context': {'default_request_id': self.id},
        }

    def _check_receipt_separation(self):
        self.ensure_one()
        if not self.env.su and self.shipped_by == self.env.user:
            raise AccessError(_('Shipment and receipt must be confirmed by different users.'))

    def _receive_quantities(self, quantities, discrepancy_reason=None, lot_quantities=None):
        self.ensure_one()
        self._check_role('ff_stock_transfer_request.group_transfer_request_receiver')
        self._check_warehouse_access('receiver')
        self._lock_request()
        self._check_receipt_separation()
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
        self.sudo().activity_feedback(['mail.mail_activity_data_todo'], user_id=self.env.uid)
        return picking

    def action_open_settlement(self):
        self.ensure_one()
        self.check_access('read')
        self._check_role('ff_stock_transfer_request.group_transfer_request_manager')
        if self.state != 'receipt_discrepancy':
            raise UserError(_('Only open receipt discrepancies can be settled.'))
        return {
            'type': 'ir.actions.act_window', 'name': _('Settle Receipt Discrepancy'),
            'res_model': 'ff.stock.transfer.receive.wizard', 'view_mode': 'form',
            'target': 'new',
            'context': {'default_request_id': self.id, 'default_resolution': 'return', 'default_settlement_mode': True},
        }

    def _settle_discrepancy(self, quantities, lot_quantities, resolution, reason):
        self.ensure_one()
        self._check_role('ff_stock_transfer_request.group_transfer_request_manager')
        self._lock_request()
        self._check_warehouse_access('receiver')
        if self.state != 'receipt_discrepancy':
            raise UserError(_('Only open receipt discrepancies can be settled.'))
        if resolution not in ('return', 'loss'):
            raise ValidationError(_('Select a valid discrepancy resolution.'))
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
        return True

    def _post_transit_loss(self, quantities, lot_quantities):
        self.ensure_one()
        company = self.company_id
        source = self._transit_location()
        destination = company.sudo().scrap_location_id
        if not destination or destination.usage != 'inventory' or destination.company_id not in (company, self.env['res.company']):
            raise UserError(_('Configure a valid company inventory loss location.'))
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

    def _refresh_state(self):
        for record in self:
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
        return True

    def _prepare_reorder_vals(self):
        self.ensure_one()
        return {
            'company_id': self.company_id.id,
            'user_id': self.user_id.id,
            'pos_config_id': self.pos_config_id.id,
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
        existing = self.search([
            ('reorder_parent_id', '=', self.id),
            ('state', 'not in', ('completed', 'cancelled', 'declined')),
        ], limit=1)
        if existing:
            return existing.get_formview_action()
        request = self.sudo().with_company(self.company_id).create(self._prepare_reorder_vals())
        request.with_user(self.env.user).check_access('read')
        self.sudo().message_post(body=_('A reorder request %s was created.', request.name), subtype_xmlid='mail.mt_note')
        return request.with_user(self.env.user).get_formview_action()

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
                    if not request.pos_config_id.active or request.user_id not in request.pos_config_id.transfer_request_user_ids:
                        continue
                    existing = self.sudo().search([
                        ('reorder_parent_id', '=', request.id),
                        ('state', 'not in', ('completed', 'cancelled', 'declined')),
                    ], limit=1)
                    if not existing:
                        child = self.sudo().with_company(request.company_id).create(request._prepare_reorder_vals())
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
        self.sudo().write({'reorder_enabled': False, 'next_reorder_date': False})
        self.sudo().message_post(body=_('Automatic reorder was stopped.'), subtype_xmlid='mail.mt_note')
        return True

    def action_view_pickings(self):
        self.ensure_one()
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
    shipped_qty = fields.Float('Shipped Quantity', compute='_compute_quantities', store=False, digits='Product Unit')
    received_qty = fields.Float('Received Quantity', compute='_compute_quantities', store=False, digits='Product Unit')
    remaining_to_ship = fields.Float(compute='_compute_quantities', string='Remaining to Ship', digits='Product Unit')
    awaiting_receipt = fields.Float(compute='_compute_quantities', string='Awaiting Receipt', digits='Product Unit')
    settled_return_qty = fields.Float(compute='_compute_quantities', string='Returned to Source', digits='Product Unit')
    settled_loss_qty = fields.Float(compute='_compute_quantities', string='Approved Loss', digits='Product Unit')
    has_discrepancy = fields.Boolean(compute='_compute_quantities')

    @api.model_create_multi
    def create(self, vals_list):
        for request in self.env['ff.stock.transfer.request'].browse(
            sorted({vals['request_id'] for vals in vals_list if vals.get('request_id')})
        ):
            request._check_draft_edit()
        return super().create(vals_list)

    def unlink(self):
        for request in self.request_id.sorted('id'):
            request._check_draft_edit()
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
        protected_fields = {'request_id', 'product_id', 'uom_id', 'requested_qty'}
        if not self.env.su and protected_fields.intersection(vals):
            self.check_access('write')
            parents = self.request_id
            if vals.get('request_id'):
                parents |= self.env['ff.stock.transfer.request'].browse(vals['request_id'])
            for request in parents.sorted('id'):
                request._lock_request()
            for line in self:
                changed = any(
                    line[field_name].id != value if field_name in {'request_id', 'product_id', 'uom_id'}
                    else line[field_name] != value
                    for field_name, value in vals.items() if field_name in protected_fields
                )
                if changed:
                    line.request_id._check_draft_edit()
                    if vals.get('request_id'):
                        self.env['ff.stock.transfer.request'].browse(vals['request_id'])._check_draft_edit()
        return super().write(vals)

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
