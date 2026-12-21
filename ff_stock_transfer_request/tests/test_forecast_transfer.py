from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestForecastTransfer(TransactionCase):

    def test_forecast_drafts_include_zero_stock_and_do_not_duplicate(self):
        company = self.env.company
        source = self.env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
        branch = self.env['stock.warehouse'].create({'name': 'Forecast Branch', 'code': 'FCB', 'company_id': company.id})
        company.write({'ff_transfer_request_main_warehouse_id': source.id,
                       'ff_forecast_history_days': 30, 'ff_forecast_coverage_days': 14,
                       'ff_forecast_safety_days': 4})
        user = self.env['res.users'].create({
            'name': 'Forecast Requester', 'login': 'forecast-requester',
            'company_id': company.id, 'company_ids': [Command.set([company.id])],
            'group_ids': [Command.set([self.env.ref('base.group_user').id,
                self.env.ref('ff_stock_transfer_request.group_transfer_request_user').id])],
        })
        user.with_company(company).property_warehouse_id = branch
        product, empty = self.env['product.product'].create([
            {'name': 'Forecast Sold', 'is_storable': True},
            {'name': 'Forecast No History', 'is_storable': True},
        ])
        self.env['stock.quant']._update_available_quantity(product, branch.lot_stock_id, 160)
        customer = self.env.ref('stock.stock_location_customers')
        move = self.env['stock.move'].create({
            'product_id': product.id, 'product_uom_qty': 150,
            'uom_id': product.uom_id.id, 'location_id': branch.lot_stock_id.id,
            'location_dest_id': customer.id, 'company_id': company.id,
        })
        move._action_confirm()
        move._action_assign()
        move.quantity = 150
        move.picked = True
        move._action_done()
        move.date = fields.Datetime.now() - timedelta(days=1)
        report = self.env['ff.stock.balance.report'].with_user(user).with_company(company)
        rows = report.search([('product_id', 'in', (product | empty).ids)])
        self.assertEqual(len(rows), 2)
        sold = rows.filtered(lambda r: r.product_id == product)
        self.assertAlmostEqual(sold.sales_qty, 150)
        self.assertAlmostEqual(sold.daily_demand_qty, 5)
        self.assertAlmostEqual(sold.forecast_need_qty, 90)
        self.assertAlmostEqual(sold.suggested_qty, 80)
        self.assertEqual(rows.filtered(lambda r: r.product_id == empty).suggested_qty, 0)
        action = sold.action_create_forecast_request()
        request = self.env['ff.stock.transfer.request'].browse(action['res_id'])
        self.assertEqual(request.state, 'draft')
        self.assertEqual(request.line_ids.requested_qty, 80)
        sold.invalidate_recordset(flush=False)
        self.assertEqual(sold.open_request_qty, 80)
        self.assertEqual(sold.suggested_qty, 0)
        with self.assertRaises(UserError):
            sold.action_create_forecast_request()
        self.env['stock.quant']._update_available_quantity(empty, branch.lot_stock_id, -3)
        branch.write({'ff_forecast_enabled': True, 'ff_forecast_user_id': user.id})
        self.env['ff.stock.transfer.request']._cron_create_forecast_drafts()
        generated = self.env['ff.stock.transfer.request'].search([
            ('destination_warehouse_id', '=', branch.id), ('line_ids.product_id', '=', empty.id)])
        self.assertEqual(len(generated), 1)
        self.assertEqual(generated.line_ids.filtered(lambda line: line.product_id == empty).requested_qty, 3)
        self.env['ff.stock.transfer.request']._cron_create_forecast_drafts()
        self.assertEqual(self.env['ff.stock.transfer.request'].search_count([
            ('destination_warehouse_id', '=', branch.id), ('line_ids.product_id', '=', product.id)]), 1)
