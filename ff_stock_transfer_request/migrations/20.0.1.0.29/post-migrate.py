from odoo import api, SUPERUSER_ID, Command


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    user_group = env.ref('ff_stock_transfer_request.group_transfer_request_user')
    legacy = env.ref('ff_stock_transfer_request.group_transfer_request_officer') | env.ref('ff_stock_transfer_request.group_transfer_request_receiver')
    # Preserve all other group memberships and per-company warehouse assignments.
    for user in legacy.user_ids.with_context(active_test=False):
        user.write({'group_ids': [Command.link(user_group.id), *[Command.unlink(group.id) for group in legacy]]})
    env['ff.stock.transfer.request']._cron_sync_transfer_activities()
