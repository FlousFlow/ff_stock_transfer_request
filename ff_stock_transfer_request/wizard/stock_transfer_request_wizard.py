from math import isfinite

from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


class StockTransferRequestShipWizard(models.TransientModel):
    _name = 'ff.stock.transfer.ship.wizard'
    _description = 'Prepare Stock Transfer Request Shipment'

    request_id = fields.Many2one('ff.stock.transfer.request', string='Request', required=True, readonly=True)
    line_ids = fields.One2many('ff.stock.transfer.ship.wizard.line', 'wizard_id', string='Line')

    has_tracking = fields.Boolean(compute='_compute_has_tracking')

    @api.depends('line_ids.lot_key')
    def _compute_has_tracking(self):
        for wizard in self:
            wizard.has_tracking = any(wizard.line_ids.mapped('lot_key'))

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        request = self.env['ff.stock.transfer.request'].browse(self.env.context.get('default_request_id')).exists()
        if request:
            request._check_shipment_preparation()
            values['request_id'] = request.id
            shipped = request._done_qty_by_product('ship')
            lines = []
            Quant = self.env['stock.quant'].sudo().with_company(request.company_id)
            location = request.sudo().source_warehouse_id.lot_stock_id
            for line in request.line_ids:
                product = line.product_id
                requested = max(line.uom_id._compute_quantity(line.requested_qty, product.uom_id) - shipped.get(product.id, 0.0), 0.0)
                available = request._source_available_qty(product)
                qty = line.prepared_ship_qty
                if product.tracking in ('lot', 'serial') and qty > 0:
                    lots = Quant._gather(product, location).lot_id
                    suggestions = {}
                    for quant, amount in Quant._get_reserve_quantity(product, location, qty):
                        if quant.lot_id:
                            suggestions[quant.lot_id.id] = suggestions.get(quant.lot_id.id, 0.0) + amount
                    for lot in lots:
                        lot_available = max(Quant._get_available_quantity(product, location, lot_id=lot), 0.0)
                        if lot_available > 0:
                            lines.append((0, 0, {'product_id': product.id, 'uom_id': product.uom_id.id,
                                'lot_key': lot.id, 'lot_reference': lot.name, 'requested_qty': qty,
                                'available_qty': lot_available, 'quantity': suggestions.get(lot.id, 0.0)}))
                    if not any(item[2]['product_id'] == product.id for item in lines):
                        raise ValidationError(_('No available lot or serial number was found for the prepared shipment.'))
                else:
                    lines.append((0, 0, {'product_id': product.id, 'uom_id': product.uom_id.id,
                        'requested_qty': requested, 'available_qty': available, 'quantity': qty}))
            values['line_ids'] = lines
        return values

    def action_fill_available(self):
        self.ensure_one()
        self.request_id._check_shipment_preparation()
        # Rebuild native removal-strategy suggestions, never silently increase prepared quantities.
        defaults = self.with_context(default_request_id=self.request_id.id).default_get(['request_id', 'line_ids'])
        self.line_ids.unlink()
        self.write({'line_ids': defaults['line_ids']})
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id,
                'view_mode': 'form', 'target': 'new', 'name': _('Prepare & Ship')}

    def action_ship(self):
        self.ensure_one()
        if not self.line_ids:
            raise ValidationError(_('No shipment lines are available to confirm.'))
        quantities, lot_quantities, seen = {}, {}, set()
        for line in self.line_ids:
            product = line.product_id
            key = (product.id, line.lot_key)
            if not product or key in seen or line.uom_id != product.uom_id:
                raise ValidationError(_('Invalid or duplicate transfer product lines.'))
            seen.add(key)
            if not isfinite(line.quantity) or line.quantity < 0:
                raise ValidationError(_('Shipment quantities cannot be negative.'))
            if line.lot_key:
                lot_quantities[key] = line.quantity
            elif product.tracking in ('lot', 'serial') and line.quantity:
                raise ValidationError(_('Selected lots or serials must match the prepared shipment quantities.'))
            quantities[product] = quantities.get(product, 0.0) + line.quantity
        if not any(qty > 0 for qty in quantities.values()):
            raise ValidationError(_('Enter at least one positive shipment quantity.'))
        self.request_id._check_shipment_preparation()
        for line in self.request_id.line_ids:
            if line.product_id.uom_id.compare(quantities.get(line.product_id, 0.0), line.prepared_ship_qty) != 0:
                raise ValidationError(_('Selected lots or serials must match the prepared shipment quantities.'))
        self.request_id._ship_quantities(quantities, lot_quantities)
        return {'type': 'ir.actions.act_window_close'}


class StockTransferRequestShipWizardLine(models.TransientModel):
    _name = 'ff.stock.transfer.ship.wizard.line'
    _description = 'Shipment Quantity'

    wizard_id = fields.Many2one('ff.stock.transfer.ship.wizard', required=True, ondelete='cascade')
    product_id = fields.Many2one('product.product', string='Product', required=True, readonly=True)
    uom_id = fields.Many2one('uom.uom', string='UoM', required=True, readonly=True)
    lot_key = fields.Integer(readonly=True)
    lot_reference = fields.Char('Lot / Serial Number', readonly=True)
    requested_qty = fields.Float('Requested', readonly=True, digits='Product Unit')
    available_qty = fields.Float('Available', readonly=True, digits='Product Unit')
    quantity = fields.Float('Quantity to Ship', required=True, digits='Product Unit')
    shortage_qty = fields.Float('Shortage', compute='_compute_shortage', digits='Product Unit')

    @api.depends('requested_qty', 'quantity')
    def _compute_shortage(self):
        for line in self:
            line.shortage_qty = max(line.requested_qty - line.quantity, 0.0)


class StockTransferRequestReceiveWizard(models.TransientModel):
    _name = 'ff.stock.transfer.receive.wizard'
    _description = 'Confirm Stock Transfer Request Receipt'

    request_id = fields.Many2one('ff.stock.transfer.request', string='Request', required=True, readonly=True)
    discrepancy_reason = fields.Text(string='Discrepancy Reason')
    settlement_mode = fields.Boolean(readonly=True, default=False)
    resolution = fields.Selection(selection='_selection_resolution')
    line_ids = fields.One2many('ff.stock.transfer.receive.wizard.line', 'wizard_id', string='Line')
    has_difference = fields.Boolean(compute='_compute_has_difference')
    has_tracking = fields.Boolean(compute='_compute_has_difference')

    @api.model
    def _selection_resolution(self):
        options = [('return', 'Return to Source')]
        if self.env.user.has_group('ff_stock_transfer_request.group_transfer_request_manager'):
            options.append(('loss', 'Inventory Loss'))
        return options

    @api.depends('line_ids.expected_qty', 'line_ids.quantity', 'line_ids.lot_key')
    def _compute_has_difference(self):
        for wizard in self:
            wizard.has_difference = any(line.uom_id and line.uom_id.compare(line.quantity, line.expected_qty) != 0 for line in wizard.line_ids)
            wizard.has_tracking = any(wizard.line_ids.mapped('lot_key'))

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        request = self.env['ff.stock.transfer.request'].browse(self.env.context.get('default_request_id')).exists()
        if request:
            request._check_role('ff_stock_transfer_request.group_transfer_request_user')
            values['request_id'] = request.id
            pending = request._pending_by_product()
            settling = values.get('settlement_mode', self.env.context.get('default_settlement_mode', False))
            if settling:
                request._check_discrepancy_warehouse_access()
            else:
                request._check_warehouse_access('receiver')
            if not settling:
                values['resolution'] = False
            if settling and values.get('resolution') not in ('return', 'loss'):
                values['resolution'] = 'return'
            if settling and values.get('resolution') == 'loss' and not request._is_manager():
                values['resolution'] = 'return'
            outstanding_lots = request._outstanding_lots()
            lines = []
            for line in request.line_ids:
                product = line.product_id
                remaining = pending.get(product.id, 0.0)
                if product.uom_id.compare(remaining, 0) <= 0:
                    continue
                if product.tracking in ('lot', 'serial'):
                    for (product_id, lot_id), qty in outstanding_lots.items():
                        if product_id != product.id:
                            continue
                        lot = self.env['stock.lot'].sudo().browse(lot_id)
                        lines.append((0, 0, {'product_id': product.id, 'uom_id': product.uom_id.id,
                                            'lot_key': lot.id, 'lot_reference': lot.name, 'expected_qty': qty, 'quantity': 0.0}))
                else:
                    lines.append((0, 0, {'product_id': product.id, 'uom_id': product.uom_id.id, 'expected_qty': remaining, 'quantity': 0.0}))
            values['line_ids'] = lines
        return values

    def action_fill_receipt(self):
        self.ensure_one()
        self.request_id._check_role('ff_stock_transfer_request.group_transfer_request_user')
        self.request_id._check_warehouse_access('receiver')
        if self.settlement_mode:
            raise ValidationError(_('Select a valid discrepancy resolution.'))
        for line in self.line_ids:
            line.quantity = line.expected_qty
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id,
                'view_mode': 'form', 'target': 'new', 'name': _('Confirm Receipt')}

    def action_receive(self):
        self.ensure_one()
        if not self.line_ids:
            raise ValidationError(_('No shipment lines are available to confirm.'))
        quantities = {}
        lot_quantities = {}
        seen = set()
        for line in self.line_ids:
            if not line.product_id or line.uom_id != line.product_id.uom_id:
                raise ValidationError(_('Invalid or duplicate transfer product lines.'))
            key = (line.product_id.id, line.lot_key)
            if key in seen:
                raise ValidationError(_('Invalid or duplicate transfer product lines.'))
            seen.add(key)
            if not isfinite(line.quantity) or line.quantity < 0:
                raise ValidationError(_('Receipt quantities cannot be negative.'))
            if line.lot_key:
                if line.product_id.tracking not in ('lot', 'serial'):
                    raise ValidationError(_('Invalid lot or serial receipt quantity.'))
                lot_quantities[key] = line.quantity
            elif line.product_id.tracking in ('lot', 'serial') and line.quantity:
                raise ValidationError(_('Select the actual lots or serial numbers for tracked products.'))
            quantities[line.product_id] = quantities.get(line.product_id, 0.0) + line.quantity
        self.request_id._check_role('ff_stock_transfer_request.group_transfer_request_user')
        if self.settlement_mode:
            self.request_id._check_discrepancy_warehouse_access()
        else:
            self.request_id._check_warehouse_access('receiver')
        pending = self.request_id._pending_by_product()
        expected_products = {line.product_id for line in self.request_id.line_ids
                             if line.product_id.uom_id.compare(pending.get(line.product_id.id, 0), 0) > 0}
        if set(quantities) != expected_products:
            raise ValidationError(_('The outstanding shipment has changed. Close and reopen this receipt to refresh the quantities.'))
        if (self.settlement_mode and self.resolution not in ('return', 'loss')) or (not self.settlement_mode and self.resolution):
            raise ValidationError(_('Select a valid discrepancy resolution.'))
        if not self.settlement_mode:
            self.request_id._receive_quantities(quantities, self.discrepancy_reason, lot_quantities)
        else:
            self.request_id._settle_discrepancy(quantities, lot_quantities, self.resolution, self.discrepancy_reason)
        return {'type': 'ir.actions.act_window_close'}


class StockTransferRequestReceiveWizardLine(models.TransientModel):
    _name = 'ff.stock.transfer.receive.wizard.line'
    _description = 'Receipt Quantity'

    wizard_id = fields.Many2one('ff.stock.transfer.receive.wizard', required=True, ondelete='cascade')
    product_id = fields.Many2one('product.product', string='Product', required=True, readonly=True)
    uom_id = fields.Many2one('uom.uom', string='UoM', required=True, readonly=True)
    lot_key = fields.Integer(readonly=True)
    lot_reference = fields.Char(string='Lot / Serial Number', readonly=True)
    expected_qty = fields.Float('Awaiting Receipt', readonly=True, digits='Product Unit')
    quantity = fields.Float('Quantity Received', required=True, digits='Product Unit')
    difference_qty = fields.Float('Remaining', compute='_compute_difference_qty', digits='Product Unit')

    @api.depends('expected_qty', 'quantity')
    def _compute_difference_qty(self):
        for line in self:
            line.difference_qty = line.expected_qty - line.quantity



class StockTransferDuplicateWizard(models.TransientModel):
    _name = 'ff.stock.transfer.duplicate.wizard'
    _description = 'Overlapping Stock Requests'

    request_id = fields.Many2one('ff.stock.transfer.request', string='Request', required=True, readonly=True)
    warning_text = fields.Text('Outstanding Quantities', readonly=True)

    def action_confirm_submission(self):
        self.ensure_one()
        self.check_access('read')
        self.request_id._check_submit_ready()
        # Explicit acknowledgement is advisory, never a bypass of request
        # authorization or validation. Re-evaluate outstanding quantities
        # for the audit trail rather than trusting text from the client.
        warning = self.request_id._duplicate_open_request_warning()
        if warning:
            self.request_id.sudo().message_post(
                body=self.env._('Overlapping open stock requests acknowledged before submission.'),
                subtype_xmlid='mail.mt_note')
        self.request_id._submit_confirmed()
        return {'type': 'ir.actions.act_window_close'}
