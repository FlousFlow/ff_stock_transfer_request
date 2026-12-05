from math import isfinite

from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


class StockTransferRequestShipWizard(models.TransientModel):
    _name = 'ff.stock.transfer.ship.wizard'
    _description = 'Prepare Stock Transfer Request Shipment'

    request_id = fields.Many2one('ff.stock.transfer.request', string='Request', required=True, readonly=True)
    line_ids = fields.One2many('ff.stock.transfer.ship.wizard.line', 'wizard_id', string='Line')

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        request = self.env['ff.stock.transfer.request'].browse(self.env.context.get('default_request_id')).exists()
        if request:
            request._check_role('ff_stock_transfer_request.group_transfer_request_officer')
            request._check_warehouse_access('source')
            values['request_id'] = request.id
            shipped = request._done_qty_by_product('ship')
            values['line_ids'] = [(0, 0, {
                'product_id': line.product_id.id,
                'uom_id': line.product_id.uom_id.id,
                'quantity': max(line.uom_id._compute_quantity(line.requested_qty, line.product_id.uom_id) - shipped.get(line.product_id.id, 0.0), 0.0),
            }) for line in request.line_ids]
        return values

    def action_ship(self):
        self.ensure_one()
        if not self.line_ids:
            raise ValidationError(_('No shipment lines are available to confirm.'))
        quantities = {}
        for line in self.line_ids:
            if not line.product_id or line.product_id in quantities or line.uom_id != line.product_id.uom_id:
                raise ValidationError(_('Invalid or duplicate transfer product lines.'))
            if not isfinite(line.quantity) or line.quantity < 0:
                raise ValidationError(_('Shipment quantities cannot be negative.'))
            quantities[line.product_id] = line.quantity
        if not any(qty > 0 for qty in quantities.values()):
            raise ValidationError(_('Enter at least one positive shipment quantity.'))
        self.request_id._ship_quantities(quantities)
        return {'type': 'ir.actions.act_window_close'}


class StockTransferRequestShipWizardLine(models.TransientModel):
    _name = 'ff.stock.transfer.ship.wizard.line'
    _description = 'Shipment Quantity'

    wizard_id = fields.Many2one('ff.stock.transfer.ship.wizard', required=True, ondelete='cascade')
    product_id = fields.Many2one('product.product', string='Product', required=True, readonly=True)
    uom_id = fields.Many2one('uom.uom', string='UoM', required=True, readonly=True)
    quantity = fields.Float('Quantity to Ship', required=True, digits='Product Unit')


class StockTransferRequestReceiveWizard(models.TransientModel):
    _name = 'ff.stock.transfer.receive.wizard'
    _description = 'Confirm Stock Transfer Request Receipt'

    request_id = fields.Many2one('ff.stock.transfer.request', string='Request', required=True, readonly=True)
    discrepancy_reason = fields.Text(string='Discrepancy Reason')
    settlement_mode = fields.Boolean(readonly=True, default=False)
    resolution = fields.Selection([('receive', 'Receive'), ('return', 'Return to Source'),
                                   ('loss', 'Inventory Loss')], default='receive', required=True)
    line_ids = fields.One2many('ff.stock.transfer.receive.wizard.line', 'wizard_id', string='Line')

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        request = self.env['ff.stock.transfer.request'].browse(self.env.context.get('default_request_id')).exists()
        if request:
            request._check_role('ff_stock_transfer_request.group_transfer_request_receiver')
            request._check_warehouse_access('receiver')
            values['request_id'] = request.id
            pending = request._pending_by_product()
            settling = values.get('settlement_mode', False)
            if settling and values.get('resolution') not in ('return', 'loss'):
                values['resolution'] = 'return'
            if settling:
                request._check_role('ff_stock_transfer_request.group_transfer_request_manager')
            outstanding_lots = request._outstanding_lots()
            lines = []
            for line in request.line_ids:
                product = line.product_id
                remaining = pending.get(product.id, 0.0)
                if product.tracking != 'none' and remaining > 0:
                    for (product_id, lot_id), qty in outstanding_lots.items():
                        if product_id != product.id:
                            continue
                        lot = self.env['stock.lot'].sudo().browse(lot_id)
                        lines.append((0, 0, {'product_id': product.id, 'uom_id': product.uom_id.id,
                                            'lot_key': lot.id, 'lot_reference': lot.name, 'quantity': 0.0 if settling else qty}))
                else:
                    lines.append((0, 0, {'product_id': product.id, 'uom_id': product.uom_id.id, 'quantity': 0.0 if settling else remaining}))
            values['line_ids'] = lines
        return values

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
                if line.product_id.tracking == 'none':
                    raise ValidationError(_('Invalid lot or serial receipt quantity.'))
                lot_quantities[key] = line.quantity
            elif line.product_id.tracking != 'none' and line.quantity:
                raise ValidationError(_('Select the actual lots or serial numbers for tracked products.'))
            quantities[line.product_id] = quantities.get(line.product_id, 0.0) + line.quantity
        if set(quantities) != set(self.request_id.line_ids.product_id):
            raise ValidationError(_('All request products must be included in the receipt.'))
        if self.settlement_mode != (self.resolution in ('return', 'loss')):
            raise ValidationError(_('Select a valid discrepancy resolution.'))
        if self.resolution == 'receive':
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
    quantity = fields.Float('Quantity Received', required=True, digits='Product Unit')
