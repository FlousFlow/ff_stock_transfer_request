"""Keep manual inter-warehouse movements inside the request workflow.

Do not change native operation types, locations, or stock rules. The private
generation scope is server-side only (never an RPC context flag).
"""
from contextlib import contextmanager
from contextvars import ContextVar

from odoo import api, models, _
from odoo.exceptions import UserError


_native_generation = ContextVar('ff_native_transfer_generation', default=False)


@contextmanager
def _native_stock_generation():
    token = _native_generation.set(True)
    try:
        yield
    finally:
        _native_generation.reset(token)


def _controlled_crossing(company, source, destination):
    if not company.sudo().ff_transfer_request_main_warehouse_id or not source or not destination:
        return False
    source, destination = source.sudo(), destination.sudo()
    if source.usage not in ('internal', 'transit') or destination.usage not in ('internal', 'transit'):
        return False
    if source == destination:
        return False
    if 'transit' in (source.usage, destination.usage):
        return True
    return bool(source.warehouse_id and destination.warehouse_id
                and source.warehouse_id != destination.warehouse_id)


def _blocked():
    raise UserError(_('Create a stock transfer request instead of a manual transfer between warehouses.'))


class IrUiMenu(models.Model):
    _inherit = 'ir.ui.menu'

    @api.model
    def _visible_menu_ids(self, debug=False):
        visible = super()._visible_menu_ids(debug)
        menu = self.env.ref('stock.int_picking', raise_if_not_found=False)
        # No persistent modifications to the standard menu: uninstall restores it.
        return visible - {menu.id} if menu else visible


class IrActionsActWindow(models.Model):
    _inherit = 'ir.actions.act_window'

    def _get_action_dict(self):
        result = super()._get_action_dict()
        overview = self.env.ref('stock.stock_picking_type_action', raise_if_not_found=False)
        if overview and self.id == overview.id:
            # Hide generic warehouse Internal Transfers cards, not dedicated
            # pick/pack/store/production operation types.
            ids = self.env['stock.warehouse'].sudo().with_context(active_test=False).search([]).int_type_id.ids
            if ids:
                result['domain'] = "(%s) + [('id', 'not in', %r)]" % (result.get('domain') or '[]', ids)
        return result


class StockMove(models.Model):
    _inherit = 'stock.move'

    def _ff_crossing(self):
        self.ensure_one()
        return _controlled_crossing(self.company_id, self.location_id, self.location_dest_id)

    def _ff_route_allows(self, source, destination):
        self.ensure_one()
        move = self.sudo()
        rule = move.rule_id
        if rule and rule.picking_type_id == move.picking_type_id:
            src = rule.location_src_id or rule.picking_type_id.default_location_src_id
            dst = rule.location_dest_id if rule.location_dest_from_rule else rule.picking_type_id.default_location_dest_id
            if src and dst and source.sudo()._child_of(src) and destination.sudo()._child_of(dst):
                return True
        original = move.origin_returned_move_id
        if original and original.state == 'done' and original.company_id == move.company_id:
            # Preserve native returns of real completed automatic operations
            # and manager-controlled returns of a request's native pickings.
            if (source.sudo()._child_of(original.location_dest_id)
                    and destination.sudo()._child_of(original.location_id)):
                if original.picking_id.transfer_request_id:
                    return self.env.user.has_group('ff_stock_transfer_request.group_transfer_request_manager')
                if original.rule_id:
                    return original._ff_route_allows(original.location_id, original.location_dest_id)
        return False

    def _ff_check_manual_crossings(self, actual=False):
        if self.env.su:
            return
        for move in self:
            if move.state in ('done', 'cancel'):
                continue
            linked = move.sudo().picking_id.transfer_request_id
            if linked and move.sudo().picking_id.transfer_request_stage == 'return':
                # The request's existing return authorization remains authoritative.
                continue
            crossing = move._ff_crossing()
            if crossing and not move._ff_route_allows(move.location_id, move.location_dest_id):
                _blocked()
            if actual:
                for line in move.sudo().move_line_ids:
                    if _controlled_crossing(move.company_id, line.location_id, line.location_dest_id):
                        if not crossing or not move._ff_route_allows(line.location_id, line.location_dest_id):
                            _blocked()

    @api.model_create_multi
    def create(self, vals_list):
        moves = super().create(vals_list)
        if not self.env.su and not _native_generation.get():
            for move in moves:
                if move._ff_crossing() and move.rule_id and not move.origin_returned_move_id:
                    _blocked()
            moves._ff_check_manual_crossings()
        return moves

    def write(self, vals):
        watched = {'location_id', 'location_dest_id', 'picking_id', 'picking_type_id', 'company_id', 'rule_id', 'origin_returned_move_id'}
        check = not self.env.su and not _native_generation.get() and bool(watched.intersection(vals))
        before = {move.id: move._ff_crossing() for move in self} if check else {}
        result = super().write(vals)
        if check:
            for move in self:
                if move._ff_crossing() and move.rule_id and (
                        not before[move.id] or 'rule_id' in vals):
                    _blocked()
            self._ff_check_manual_crossings()
        return result

    def _assign_picking(self):
        with _native_stock_generation():
            return super()._assign_picking()

    def _push_apply(self):
        with _native_stock_generation():
            return super()._push_apply()

    def _create_backorder(self):
        with _native_stock_generation():
            return super()._create_backorder()

    def _action_done(self, cancel_backorder=False):
        self._ff_check_manual_crossings(actual=True)
        return super()._action_done(cancel_backorder=cancel_backorder)


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    def _ff_check_manual_crossings(self, actual=False):
        if self.env.su:
            return
        for picking in self:
            if picking.state in ('done', 'cancel') or picking.sudo().transfer_request_id:
                continue
            if picking.move_ids:
                picking.move_ids._ff_check_manual_crossings(actual=actual)
            elif _controlled_crossing(picking.company_id, picking.location_id, picking.location_dest_id):
                _blocked()

    @api.model_create_multi
    def create(self, vals_list):
        pickings = super().create(vals_list)
        if not _native_generation.get():
            pickings._ff_check_manual_crossings()
        return pickings

    def write(self, vals):
        result = super().write(vals)
        if not _native_generation.get() and {'location_id', 'location_dest_id', 'picking_type_id', 'company_id', 'move_ids', 'move_line_ids'}.intersection(vals):
            self._ff_check_manual_crossings()
        return result

    def action_confirm(self):
        if not _native_generation.get():
            self._ff_check_manual_crossings()
        return super().action_confirm()

    def button_validate(self):
        self._ff_check_manual_crossings(actual=True)
        return super().button_validate()

    def _create_backorder_picking(self):
        with _native_stock_generation():
            return super()._create_backorder_picking()
