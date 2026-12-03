from odoo import Command, SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    params = env['ir.config_parameter'].sudo()
    warehouse_id = params.get_int('ff_stock_transfer_request.main_warehouse_id')
    transit_id = params.get_int('ff_stock_transfer_request.transit_location_id')
    warehouse = env['stock.warehouse'].browse(warehouse_id).exists() if warehouse_id else env['stock.warehouse']
    transit = env['stock.location'].browse(transit_id).exists() if transit_id else env['stock.location']

    if warehouse:
        company = warehouse.company_id
        if not company.ff_transfer_request_main_warehouse_id:
            company.ff_transfer_request_main_warehouse_id = warehouse
    if transit and transit.usage == 'transit':
        companies = transit.company_id or env['res.company'].search([])
        for company in companies:
            if not company.ff_transfer_request_transit_location_id:
                company.ff_transfer_request_transit_location_id = transit

    User = env['res.users'].with_context(active_test=False)
    officer_group = env.ref('ff_stock_transfer_request.group_transfer_request_officer')
    requester_group = env.ref('ff_stock_transfer_request.group_transfer_request_user')
    receiver_group = env.ref('ff_stock_transfer_request.group_transfer_request_receiver')

    for user in User.search([]):
        for company in user.company_ids:
            has_default_warehouse = 'property_warehouse_id' in user._fields
            warehouse = (
                user.with_company(company).property_warehouse_id
                if has_default_warehouse else company.ff_transfer_request_main_warehouse_id
            )
            if not warehouse or warehouse.company_id != company:
                continue
            if officer_group in user.all_group_ids:
                warehouse.write({'transfer_request_officer_ids': [Command.link(user.id)]})
            pos_domain = [('company_id', '=', company.id), ('active', '=', True)]
            if has_default_warehouse:
                pos_domain.append(('warehouse_id', '=', warehouse.id))
            pos_configs = env['pos.config'].search(pos_domain, limit=0 if has_default_warehouse else 2)
            # Without an old default-warehouse field, assign staff only when
            # there is exactly one POS in the company; otherwise leave mapping
            # explicit rather than granting access across multiple branches.
            if not has_default_warehouse and len(pos_configs) != 1:
                pos_configs = env['pos.config']
            if requester_group in user.all_group_ids and pos_configs:
                pos_configs.write({'transfer_request_user_ids': [Command.link(user.id)]})
            if receiver_group in user.all_group_ids and pos_configs:
                pos_configs.write({'transfer_request_receiver_ids': [Command.link(user.id)]})

    for request in env['ff.stock.transfer.request'].search([]):
        if not request.pos_config_id:
            candidates = env['pos.config'].search([
                ('company_id', '=', request.company_id.id),
                ('warehouse_id', '=', request.destination_warehouse_id.id),
                ('active', '=', True),
            ], limit=2)
            if len(candidates) == 1:
                request.write({'pos_config_id': candidates.id})
        if request.state == 'partially_shipped':
            done_shipments = request.picking_ids.filtered(
                lambda picking: picking.transfer_request_stage == 'ship' and picking.state == 'done'
            )
            request.state = 'awaiting_receipt' if done_shipments else 'submitted'

    # The previous global setting is obsolete after company-specific values are copied.
    params.set_str('ff_stock_transfer_request.main_warehouse_id', None)
    params.set_str('ff_stock_transfer_request.transit_location_id', None)
