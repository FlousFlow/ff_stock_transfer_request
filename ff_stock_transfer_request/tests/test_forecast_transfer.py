from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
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

    def test_category_targets_blend_with_selling_days(self):
        company = self.env.company
        company.write({'ff_forecast_history_days': 30, 'ff_forecast_coverage_days': 14,
                       'ff_forecast_safety_days': 4, 'ff_forecast_transition_sales_days': 2})
        branch = self.env['stock.warehouse'].create({'name': 'Target Branch', 'code': 'FTB', 'company_id': company.id})
        parent = self.env['product.category'].create({'name': 'Target Parent'})
        child = self.env['product.category'].create({'name': 'Target Child', 'parent_id': parent.id})
        product = self.env['product.product'].create({'name': 'Target Product', 'is_storable': True, 'categ_id': child.id})
        Target = self.env['ff.transfer.forecast.target']
        Target.create([
            {'company_id': company.id, 'category_id': parent.id, 'target_qty': 100},
            {'company_id': company.id, 'category_id': child.id, 'target_qty': 80},
            {'company_id': company.id, 'category_id': child.id, 'warehouse_id': branch.id, 'target_qty': 60},
        ])
        self.env['stock.quant']._update_available_quantity(product, branch.lot_stock_id, 10)
        Report = self.env['ff.stock.balance.report']
        domain = [('warehouse_id', '=', branch.id), ('product_id', '=', product.id)]

        def balance():
            return Report.search(domain)

        self.assertEqual(balance().opening_target_qty, 60)
        self.assertEqual(balance().forecast_weight, 0)
        self.assertEqual(balance().suggested_qty, 50)
        customer = self.env.ref('stock.stock_location_customers')
        for day in (1, 2):
            self.env['stock.quant']._update_available_quantity(product, branch.lot_stock_id, 30)
            move = self.env['stock.move'].create({
                'product_id': product.id, 'product_uom_qty': 30, 'uom_id': product.uom_id.id,
                'location_id': branch.lot_stock_id.id, 'location_dest_id': customer.id,
                'company_id': company.id,
            })
            move._action_confirm()
            move._action_assign()
            move.quantity = 30
            move.picked = True
            move._action_done()
            move.date = fields.Datetime.now() - timedelta(days=day)
            row = balance()
            self.assertEqual(row.forecast_weight, day * 50)
            self.assertAlmostEqual(row.forecast_need_qty, 39 if day == 1 else 36)
            self.assertAlmostEqual(row.suggested_qty, 29 if day == 1 else 26)

    def test_target_configuration_requires_manager(self):
        company = self.env.company
        def make_user(login, group):
            return self.env['res.users'].create({
                'name': login, 'login': login, 'company_id': company.id,
                'company_ids': [Command.set([company.id])],
                'group_ids': [Command.set([self.env.ref('base.group_user').id, self.env.ref(group).id])],
            })
        manager = make_user('forecast-target-manager', 'ff_stock_transfer_request.group_transfer_request_manager')
        user = make_user('forecast-target-user', 'ff_stock_transfer_request.group_transfer_request_user')
        category = self.env['product.category'].create({'name': 'Permission Target Category'})
        Target = self.env['ff.transfer.forecast.target']
        target = Target.with_user(manager).create({'company_id': company.id, 'category_id': category.id, 'target_qty': 12})
        self.assertEqual(target.with_user(manager).target_qty, 12)
        self.assertTrue(Target.with_user(manager).get_view(
            view_id=self.env.ref('ff_stock_transfer_request.view_forecast_target_list').id, view_type='list')['arch'])
        with self.assertRaises(AccessError):
            Target.with_user(user).create({'company_id': company.id, 'category_id': category.id, 'target_qty': 5})
