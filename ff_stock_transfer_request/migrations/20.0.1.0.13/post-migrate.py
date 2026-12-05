from odoo import SUPERUSER_ID, api

def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    for request in env['ff.stock.transfer.request'].search([]):
        shipments = request.outgoing_picking_ids.filtered(lambda picking: picking.state == 'done')
        locations = shipments.location_dest_id
        if len(locations) == 1 and locations.usage == 'transit':
            request.transit_location_id = locations
        if request.state == 'completed' and request.receipt_confirmed and request.pending_receipt_qty > 0:
            request.state = 'receipt_discrepancy'
        if request.reorder_parent_id and request.reorder_enabled:
            request.reorder_enabled = False
