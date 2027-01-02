from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestStockTransferRequestSecurity(TransactionCase):
    def _assign_warehouse(self, warehouse, name=None, requesters=None, receivers=None):
        for user in (requesters or self.env['res.users']) | (receivers or self.env['res.users']):
            user.with_company(warehouse.company_id).property_warehouse_id = warehouse
        return warehouse

    def test_request_user_can_submit_draft_request_and_post_chatter(self):
        company = self.env.company
        source = self.env["stock.warehouse"].search(
            [("company_id", "=", company.id)], limit=1
        )
        company.ff_transfer_request_main_warehouse_id = source
        destination = self.env["stock.warehouse"].create({
            "name": "Transfer Request Test Warehouse",
            "code": "TRT",
            "company_id": company.id,
        })
        user = self.env["res.users"].create({
            "name": "Transfer Request Test User",
            "login": "transfer-request-test-user",
            "company_id": company.id,
            "company_ids": [Command.set([company.id])],
            "group_ids": [Command.set([
                self.env.ref("base.group_user").id,
                self.env.ref("ff_stock_transfer_request.group_transfer_request_user").id,
            ])],
        })
        pos = self._assign_warehouse(destination, "Transfer Request Test POS", requesters=user)
        product = self.env["product.product"].create({
            "name": "Transfer Request Test Product",
            "is_storable": True,
        })
        request = self.env["ff.stock.transfer.request"].create({
            "company_id": company.id,
            "user_id": user.id,
            "source_warehouse_id": source.id,
            "destination_warehouse_id": pos.id,
            "line_ids": [Command.create({
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "requested_qty": 1,
            })],
        })
        self.assertEqual(request.with_user(user).allowed_warehouse_ids.ids, [pos.id])
        self.assertEqual(self.env['ff.stock.transfer.request'].with_user(user).default_get(['company_id', 'destination_warehouse_id'])['destination_warehouse_id'], pos.id)
        self.assertTrue(request.with_user(user).can_edit)
        self.assertEqual(request.with_user(user).destination_warehouse_id.display_name, destination.display_name)
        with self.assertRaises(AccessError):
            user.with_user(user).write({'property_warehouse_id': source.id})
        action = self.env.ref('ff_stock_transfer_request.action_transfer_request_home').with_user(user).run()
        self.assertEqual(action['context']['search_default_my_work'], 1)
        self.assertFalse(action['context']['ff_is_source'])
        for queue, filter_name in [('my_requests', 'my_requests'), ('awaiting_ship', 'awaiting_ship'),
                                   ('awaiting_receipt', 'awaiting_receipt')]:
            action = self.env.ref('ff_stock_transfer_request.action_transfer_queue_' + queue).with_user(user).run()
            self.assertEqual(action['context']['search_default_' + filter_name], 1)
            self.assertEqual(action['context']['ff_assigned_warehouse_id'], destination.id)
        history = self.env.ref('ff_stock_transfer_request.action_transfer_queue_all').with_user(user).run()
        self.assertFalse(any(key.startswith('search_default_') for key in history['context']))
        self.assertIn(product.uom_id, request.line_ids.allowed_uom_ids)
        other_pos = self.env["stock.warehouse"].create({"name": "Unauthorized Branch", "code": "UBR", "company_id": company.id})
        with self.assertRaises(AccessError):
            request.with_user(user).write({'destination_warehouse_id': other_pos.id})
        other_source = self.env['stock.warehouse'].create({
            'name': 'Unauthorized Source Warehouse', 'code': 'USW', 'company_id': company.id,
        })
        with self.assertRaises(ValidationError):
            request.with_user(user).write({'source_warehouse_id': other_source.id})
        self.env['ff.transfer.supply.route'].create({
            'company_id': company.id, 'destination_id': destination.id,
            'source_ids': [Command.set([source.id, other_source.id])], 'default_source_id': source.id,
        })
        request.with_user(user).write({'source_warehouse_id': other_source.id})
        self.assertEqual(request.source_warehouse_id, other_source)
        request.with_user(user).write({'source_warehouse_id': source.id})

        try:
            request.with_user(user).action_submit()
        except AccessError as error:
            self.fail(f"Submitting a draft request should allow its chatter post: {error}")

        self.assertEqual(request.state, "submitted")
        with self.assertRaises((AccessError, UserError)):
            request.with_user(user).unlink()
        with self.assertRaises((AccessError, UserError)):
            request.line_ids.with_user(user).unlink()
        self.assertEqual(request.destination_warehouse_id, destination)
        self.assertEqual(request.submitted_by, user)
        self.assertTrue(request.message_ids.filtered(
            lambda message: "Request submitted for warehouse preparation." in message.body
        ))

        line = request.line_ids.with_user(user)
        self.assertTrue(line.has_access("write"))
        self.assertEqual(line.web_read({"requested_qty": {}})[0]["requested_qty"], 1)
        # Odoo's form machinery may send unchanged x2many values while opening
        # a submitted request. Such no-op writes must not raise a false error.
        line.write({"requested_qty": 1})
        line.write({"product_id": product.id, "uom_id": product.uom_id.id})
        with self.assertRaisesRegex(UserError, "only be changed while the request is in draft"):
            line.write({"requested_qty": 2})

    def test_authorized_manager_can_ship_and_receive_same_request(self):
        company = self.env.company
        main = self.env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
        company.ff_transfer_request_main_warehouse_id = main
        branch = self.env['stock.warehouse'].create({
            'name': 'Same Manager Branch', 'code': 'SMB', 'company_id': company.id,
        })
        manager = self.env['res.users'].create({
            'name': 'Same Shipment Receipt Manager', 'login': 'same-shipment-receipt-manager',
            'company_id': company.id, 'company_ids': [Command.set([company.id])],
            'group_ids': [Command.set([self.env.ref('base.group_user').id,
                self.env.ref('ff_stock_transfer_request.group_transfer_request_manager').id])],
        })
        product = self.env['product.product'].create({
            'name': 'Same Manager Product', 'is_storable': True,
        })
        self.env['stock.quant']._update_available_quantity(product, main.lot_stock_id, 5)
        request = self.env['ff.stock.transfer.request'].with_user(manager).create({
            'company_id': company.id, 'destination_warehouse_id': branch.id,
            'line_ids': [Command.create({'product_id': product.id,
                'uom_id': product.uom_id.id, 'requested_qty': 3})],
        })
        request.action_submit()
        request._ship_quantities({product: 3})
        self.assertEqual(request.shipped_by, manager)
        self.assertTrue(request.can_receive)
        activities = request.sudo().activity_search(['ff_stock_transfer_request.activity_transfer_receive'])
        self.assertIn(manager, activities.user_id)
        action = request.action_confirm_receipt()
        Wizard = self.env[action['res_model']].with_user(manager).with_context(**action['context'])
        wizard = Form(Wizard, view='ff_stock_transfer_request.view_transfer_receive_wizard_form').save()
        wizard.action_fill_receipt()
        wizard.action_receive()
        self.assertEqual(request.state, 'completed')
        self.assertEqual(request.shipped_by, manager)
        self.assertEqual(request.received_by, manager)
        self.assertEqual(request.pending_receipt_qty, 0)
        self.assertEqual(self.env['stock.quant']._get_available_quantity(product, branch.lot_stock_id), 3)
        self.assertFalse(request.sudo().activity_search(['ff_stock_transfer_request.activity_transfer_receive']))

    def test_branch_to_branch_and_branch_to_main_stock_and_permissions(self):
        company = self.env.company
        Warehouse = self.env['stock.warehouse']
        main = Warehouse.search([('company_id', '=', company.id)], limit=1)
        company.ff_transfer_request_main_warehouse_id = main
        first = Warehouse.create({'name': 'Direction First', 'code': 'DFA', 'company_id': company.id})
        second = Warehouse.create({'name': 'Direction Second', 'code': 'DFB', 'company_id': company.id})

        def make_user(login, warehouse):
            user = self.env['res.users'].create({
                'name': login, 'login': login, 'company_id': company.id,
                'company_ids': [Command.set([company.id])],
                'group_ids': [Command.set([self.env.ref('base.group_user').id,
                    self.env.ref('ff_stock_transfer_request.group_transfer_request_user').id])],
            })
            user.with_company(company).property_warehouse_id = warehouse
            return user

        sender = make_user('direction-sender', first)
        receiver = make_user('direction-receiver', second)
        main_user = make_user('direction-main', main)
        product = self.env['product.product'].create({'name': 'Direction Test Product', 'is_storable': True})
        Quant = self.env['stock.quant']
        Quant._update_available_quantity(product, first.lot_stock_id, 10)
        Request = self.env['ff.stock.transfer.request']
        ship_type = 'ff_stock_transfer_request.activity_transfer_ship'
        receive_type = 'ff_stock_transfer_request.activity_transfer_receive'

        for destination in (second, main):
            self.env['ff.transfer.supply.route'].create({
                'company_id': company.id, 'destination_id': destination.id,
                'source_ids': [Command.set([first.id])], 'default_source_id': first.id,
            })
        for destination, requester, outsider in [(second, receiver, main_user), (main, main_user, receiver)]:
            with self.subTest(destination=destination.name):
                initial_source = Quant._get_available_quantity(product, first.lot_stock_id)
                initial_dest = Quant._get_available_quantity(product, destination.lot_stock_id)
                request = Request.with_user(requester).create({
                    'source_warehouse_id': first.id,
                    'line_ids': [Command.create({'product_id': product.id,
                        'uom_id': product.uom_id.id, 'requested_qty': 3})],
                })
                self.assertEqual(request.destination_warehouse_id, destination)
                self.assertEqual(request.source_warehouse_id, first)
                self.assertFalse(request.with_user(sender).has_access('read'))
                request.action_submit()
                self.assertTrue(request.with_user(sender).can_ship)
                self.assertFalse(request.can_ship)
                self.assertFalse(request.with_user(outsider).has_access('read'))
                self.assertIn(sender, request.sudo().activity_search([ship_type]).user_id)
                with self.assertRaises((AccessError, UserError)), self.env.cr.savepoint():
                    request.write({'source_warehouse_id': outsider.with_company(company).property_warehouse_id.id})
                with self.assertRaises(AccessError), self.env.cr.savepoint():
                    request._ship_quantities({product: 3})
                request.with_user(sender)._ship_quantities({product: 3})
                self.assertEqual(request.state, 'awaiting_receipt')
                self.assertEqual(request.shipped_by, sender)
                self.assertEqual(Quant._get_available_quantity(product, first.lot_stock_id), initial_source - 3)
                self.assertEqual(Quant._get_available_quantity(product, destination.lot_stock_id), initial_dest)
                self.assertTrue(request.can_receive)
                self.assertFalse(request.with_user(sender).can_receive)
                self.assertIn(requester, request.sudo().activity_search([receive_type]).user_id)
                action = request.action_confirm_receipt()
                Wizard = self.env[action['res_model']].with_user(requester).with_context(**action['context'])
                wizard = Form(Wizard, view='ff_stock_transfer_request.view_transfer_receive_wizard_form').save()
                wizard.action_fill_receipt()
                wizard.action_receive()
                self.assertEqual(request.state, 'completed')
                self.assertEqual(request.received_by, requester)
                self.assertEqual(request.pending_receipt_qty, 0)
                self.assertEqual(Quant._get_available_quantity(product, destination.lot_stock_id), initial_dest + 3)
                self.assertEqual(request.sudo().outgoing_picking_ids.location_id, first.lot_stock_id)
                self.assertEqual(request.sudo().incoming_picking_ids.location_dest_id, destination.lot_stock_id)
                self.assertFalse(request.sudo().activity_search([receive_type]))
                reorder = Request.browse(request.action_reorder()['res_id'])
                self.assertEqual(reorder.source_warehouse_id, first)
                self.assertEqual(reorder.destination_warehouse_id, destination)

    def test_duplicate_warning_and_withdraw_before_preparation(self):
        company = self.env.company
        main = self.env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
        company.ff_transfer_request_main_warehouse_id = main
        branch = self.env['stock.warehouse'].create({'name': 'Duplicate Branch', 'code': 'DPB', 'company_id': company.id})
        other = self.env['stock.warehouse'].create({'name': 'Other Duplicate Branch', 'code': 'ODB', 'company_id': company.id})
        def make_user(login, warehouse):
            user = self.env['res.users'].create({
                'name': login, 'login': login, 'company_id': company.id,
                'company_ids': [Command.set([company.id])],
                'group_ids': [Command.set([self.env.ref('base.group_user').id,
                    self.env.ref('ff_stock_transfer_request.group_transfer_request_user').id])],
            })
            user.with_company(company).property_warehouse_id = warehouse
            return user
        first = make_user('dup-first', branch)
        second = make_user('dup-second', branch)
        officer = make_user('dup-officer', main)
        outsider = make_user('dup-outsider', other)
        product = self.env['product.product'].create({'name': 'Duplicate Test Product', 'is_storable': True})
        self.env['stock.quant']._update_available_quantity(product, main.lot_stock_id, 50)
        Request = self.env['ff.stock.transfer.request']
        def create_request(user, qty):
            return Request.with_user(user).create({
                'line_ids': [Command.create({'product_id': product.id, 'uom_id': product.uom_id.id, 'requested_qty': qty})],
            })
        original = create_request(first, 10)
        candidate = create_request(second, 3)
        self.assertFalse(candidate._duplicate_open_request_warning())
        original.action_submit()
        self.assertTrue(original.can_withdraw)
        self.assertFalse(original.with_user(second).can_withdraw)
        with self.assertRaises(AccessError):
            original.with_user(second).action_withdraw()
        with self.assertRaises(AccessError):
            original.with_user(outsider).action_withdraw()
        warning = candidate.action_submit()
        self.assertEqual(warning['res_model'], 'ff.stock.transfer.duplicate.wizard')
        self.assertIn('10.0', warning['context']['default_warning_text'])
        self.assertEqual(candidate.state, 'draft')
        self.assertFalse(create_request(outsider, 2)._duplicate_open_request_warning())
        self.assertTrue(original.sudo().activity_search(['ff_stock_transfer_request.activity_transfer_ship']))
        original.action_withdraw()
        self.assertEqual(original.state, 'draft')
        self.assertFalse(original.submitted_by)
        self.assertFalse(original.submitted_at)
        self.assertFalse(original.sudo().activity_search(['ff_stock_transfer_request.activity_transfer_ship']))
        self.assertFalse(original.with_user(officer).has_access('read'))
        self.assertTrue(original.can_edit)
        self.assertFalse(candidate._duplicate_open_request_warning())
        original.action_submit()
        warning = candidate.action_submit()
        wizard = self.env[warning['res_model']].with_user(second).with_context(**warning['context']).create({})
        wizard.action_confirm_submission()
        self.assertEqual(candidate.state, 'submitted')
        self.assertTrue(candidate.sudo().message_ids.filtered(lambda message: 'Overlapping open stock requests acknowledged' in message.body))
        original.with_user(officer).action_fill_prepared_shipment()
        self.assertTrue(original.preparation_started)
        self.assertFalse(original.can_withdraw)
        with self.assertRaisesRegex(UserError, 'before warehouse preparation'):
            original.action_withdraw()
        original.with_user(officer).action_release_preparation()
        with self.assertRaisesRegex(UserError, 'before warehouse preparation'):
            original.action_withdraw()
        original.with_user(officer)._ship_quantities({product: 4})
        third = create_request(first, 1)
        self.assertIn('in transit 4.0', third._duplicate_open_request_warning())
        self.assertIn('awaiting shipment 3.0', third._duplicate_open_request_warning())
        with self.assertRaisesRegex(UserError, 'before warehouse preparation'):
            original.action_withdraw()

    def test_requester_cannot_choose_a_warehouse_they_are_not_assigned_to(self):
        company = self.env.company
        warehouse = self.env["stock.warehouse"].create({
            "name": "Unassigned Transfer Test Warehouse",
            "code": "UTW",
            "company_id": company.id,
        })
        self.env.company.ff_transfer_request_main_warehouse_id = self.env['stock.warehouse'].search(
            [('company_id', '=', self.env.company.id)], limit=1,
        )
        user = self.env["res.users"].create({
            "name": "Unassigned Branch Test User",
            "login": "unassigned-branch-transfer-user",
            "company_id": company.id,
            "company_ids": [Command.set([company.id])],
            "group_ids": [Command.set([
                self.env.ref("base.group_user").id,
                self.env.ref("ff_stock_transfer_request.group_transfer_request_user").id,
            ])],
        })
        pos = self._assign_warehouse(warehouse, "Unassigned Transfer Test POS")

        with self.assertRaises((AccessError, UserError)):
            self.env["ff.stock.transfer.request"].with_user(user).create({
                "company_id": company.id,
                "destination_warehouse_id": pos.id,
            })

    def test_partial_shipment_and_actual_receipt_use_native_stock_moves(self):
        company = self.env.company
        source = self.env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
        company.ff_transfer_request_main_warehouse_id = source
        destination = self.env['stock.warehouse'].create({
            'name': 'Partial Transfer Destination', 'code': 'PTD', 'company_id': company.id,
        })

        def make_user(name, login, group_xmlids):
            values = {
                'name': name,
                'login': login,
                'company_id': company.id,
                'company_ids': [Command.set([company.id])],
                'group_ids': [Command.set([
                    self.env.ref('base.group_user').id,
                    *(self.env.ref(xmlid).id for xmlid in group_xmlids),
                ])],
            }
            return self.env['res.users'].create(values)

        requester = make_user(
            'Partial Transfer Requester', 'partial-transfer-requester',
            ['ff_stock_transfer_request.group_transfer_request_user'],
        )
        officer = make_user(
            'Main Warehouse Officer', 'partial-transfer-officer',
            ['ff_stock_transfer_request.group_transfer_request_user'],
        )
        self.assertTrue(officer.has_group('ff_stock_transfer_request.group_transfer_request_user'))
        officer.with_company(company).property_warehouse_id = source
        second_officer = make_user('Second Officer', 'partial-transfer-second-officer', ['ff_stock_transfer_request.group_transfer_request_user'])
        second_officer.with_company(company).property_warehouse_id = source
        manager = make_user('Transfer Manager', 'partial-transfer-manager', ['ff_stock_transfer_request.group_transfer_request_manager'])
        receiver = make_user(
            'Branch Receiver', 'partial-transfer-receiver',
            ['ff_stock_transfer_request.group_transfer_request_user'],
        )
        pos = self._assign_warehouse(
            destination, 'Partial Transfer POS', requesters=requester, receivers=receiver,
        )
        product = self.env['product.product'].create({
            'name': 'Partial Transfer Test Product', 'is_storable': True,
        })
        self.env['stock.quant']._update_available_quantity(product, source.lot_stock_id, 10)
        request = self.env['ff.stock.transfer.request'].with_user(requester).create({
            'company_id': company.id,
            'source_warehouse_id': source.id,
            'destination_warehouse_id': pos.id,
            'line_ids': [Command.create({
                'product_id': product.id, 'uom_id': product.uom_id.id, 'requested_qty': 5,
            })],
        })
        self.assertIn(officer, request._warehouse_officers())
        foreign_warehouse = self.env['stock.warehouse'].create({'name': 'Foreign Branch', 'code': 'FBR', 'company_id': company.id})
        foreign_user = make_user('Foreign Branch User', 'foreign-branch-transfer-user', ['ff_stock_transfer_request.group_transfer_request_user'])
        foreign_user.with_company(company).property_warehouse_id = foreign_warehouse
        self.assertFalse(request.with_user(officer).has_access('read'))
        self.assertFalse(request.with_user(receiver).has_access('read'))
        self.assertFalse(request.with_user(foreign_user).has_access('read'))
        self.assertFalse(request.line_ids.with_user(receiver).has_access('read'))
        request.with_user(requester).action_submit()
        self.assertTrue(request.with_user(receiver).has_access('read'))
        self.assertTrue(request.with_user(officer).has_access('read'))
        self.assertFalse(request.with_user(foreign_user).has_access('read'))
        self.assertFalse(request.line_ids.with_user(foreign_user).has_access('read'))
        with self.assertRaises(AccessError):
            request.line_ids.with_user(receiver).write({'company_id': company.id})
        with self.assertRaises((AccessError, UserError)):
            request.with_user(receiver).write({'requested_delivery_date': False})

        self.assertTrue(request.sudo().activity_ids.filtered(lambda activity: activity.user_id == officer))
        self.assertTrue(request.with_user(officer).can_ship)
        ship_type = 'ff_stock_transfer_request.activity_transfer_ship'
        receive_type = 'ff_stock_transfer_request.activity_transfer_receive'
        ship_recipients = set(request.sudo().activity_search([ship_type]).user_id.ids)
        self.assertTrue({officer.id, second_officer.id}.issubset(ship_recipients))
        request._sync_transfer_activities()
        synced_ship_activities = request.sudo().activity_search([ship_type])
        self.assertEqual(len(synced_ship_activities), len(synced_ship_activities.user_id))
        self.assertTrue({officer.id, second_officer.id}.issubset(set(synced_ship_activities.user_id.ids)))
        automated = request.sudo().activity_search([ship_type]).filtered(lambda a: a.user_id == officer)
        with self.assertRaisesRegex(UserError, 'Workflow tasks are managed automatically'):
            automated.with_user(officer).action_feedback()
        with self.assertRaises(UserError):
            automated.with_user(officer).unlink()
        with self.assertRaises(UserError):
            automated.with_user(officer).write({'date_deadline': fields.Date.today()})
        manual = request.sudo().activity_schedule('mail.mail_activity_data_todo', user_id=officer.id, automated=False)
        manual.with_user(officer).action_feedback()
        second_officer.with_company(company).property_warehouse_id = foreign_warehouse
        reassigned_ship_users = set(request.sudo().activity_search([ship_type]).user_id.ids)
        self.assertIn(officer.id, reassigned_ship_users)
        self.assertNotIn(second_officer.id, reassigned_ship_users)
        second_officer.with_company(company).property_warehouse_id = source
        restored_ship_users = set(request.sudo().activity_search([ship_type]).user_id.ids)
        self.assertTrue({officer.id, second_officer.id}.issubset(restored_ship_users))
        self.assertFalse(request.with_user(requester).can_ship)
        action = self.env.ref('ff_stock_transfer_request.action_transfer_request_home').with_user(officer).run()
        self.assertEqual(action['context']['search_default_my_work'], 1)
        self.assertTrue(action['context']['ff_is_source'])
        self.assertNotEqual(action['context'].get('create'), False)
        branch_action = self.env.ref('ff_stock_transfer_request.action_transfer_request_home').with_user(requester).run()
        self.assertNotIn('search_default_awaiting_ship', branch_action['context'])
        self.assertNotEqual(branch_action['context'].get('create'), False)
        with self.assertRaises((AccessError, UserError)):
            self.env[request._name].with_user(officer).create({'destination_warehouse_id': destination.id})
        ship_defaults = self.env['ff.stock.transfer.ship.wizard'].with_user(officer).with_context(default_request_id=request.id).default_get(['request_id', 'line_ids'])
        self.assertEqual(ship_defaults['line_ids'][0][2]['available_qty'], 10)
        self.assertEqual(ship_defaults['line_ids'][0][2]['requested_qty'], 5)
        wizard = self.env['ff.stock.transfer.ship.wizard'].with_user(officer).create({
            'request_id': request.id,
            'line_ids': [Command.create({'product_id': product.id, 'uom_id': product.uom_id.id, 'quantity': 0})],
        })
        with self.assertRaisesRegex(ValidationError, 'positive shipment quantity'):
            wizard.action_ship()
        self.assertFalse(request.sudo().picking_ids)
        operational = request.with_user(officer)
        self.assertEqual(operational.shipment_line_ids.source_available_qty, 10)
        self.assertEqual(operational.shipment_line_ids.prepared_ship_qty, 0)
        with self.assertRaisesRegex(ValidationError, 'positive shipment quantity'):
            operational.action_ship_prepared()
        self.assertFalse(request.sudo().picking_ids)
        operational.action_fill_prepared_shipment()
        self.assertEqual(operational.shipment_line_ids.prepared_ship_qty, 5)
        self.assertEqual(request.prepared_by, officer)
        request.with_user(second_officer).action_fill_prepared_shipment()
        self.assertEqual(request.prepared_by, second_officer)
        with self.assertRaises(AccessError):
            request.with_user(requester).write({'shipment_line_ids': [Command.update(request.line_ids.id, {'prepared_ship_qty': 2})]})
        with self.assertRaises(AccessError):
            request.with_user(requester).write({'shipment_line_ids': [Command.update(request.line_ids.id, {'requested_qty': 3})]})
        operational.write({'shipment_line_ids': [Command.update(request.line_ids.id, {'prepared_ship_qty': 3})]})
        self.assertEqual(request.line_ids.requested_qty, 5)
        self.assertEqual(operational.shipment_line_ids.shipment_shortage_qty, 2)
        operational.action_ship_prepared()
        shipment = request.sudo().outgoing_picking_ids
        request.invalidate_recordset()
        self.assertEqual(shipment.state, 'done')
        self.assertEqual(request.state, 'awaiting_receipt')
        self.assertEqual(request.total_shipped_qty, 3)
        self.env.flush_all()
        balance_domain = [('warehouse_id', '=', destination.id), ('product_id', '=', product.id)]
        balance = self.env['ff.stock.balance.report'].with_user(receiver).search(balance_domain)
        self.assertEqual(balance.in_transit_qty, 3)
        self.assertEqual(balance.on_hand_qty, 0)
        self.assertEqual(request.line_ids.requested_qty, 5)
        self.assertEqual(shipment.move_ids.product_uom_qty, 3)
        self.assertEqual(request.pending_ship_qty, 2)
        self.assertTrue(request.with_user(requester).has_unshipped_qty)
        self.env.flush_all()
        report = self.env['ff.stock.transfer.performance.report'].with_user(manager).search([('request_id', '=', request.id)])
        self.assertEqual(report.request_count, 1)
        self.assertEqual(report.open_count, 1)
        self.assertEqual(report.in_transit_count, 1)
        self.assertEqual(report.short_shipment_count, 1)
        self.assertAlmostEqual(report.fulfillment_rate, 60.0)
        with self.assertRaises(AccessError):
            self.env['ff.stock.transfer.performance.report'].with_user(requester).search([])
        self.assertTrue(request.with_user(receiver).can_receive)
        self.assertTrue(request.with_user(requester).can_receive)
        self.assertFalse(request.with_user(foreign_user).has_access('read'))
        with self.assertRaises(AccessError):
            request.with_user(foreign_user).action_confirm_receipt()
        self.assertFalse(request.with_user(officer).can_receive)
        with self.assertRaises(AccessError):
            request.with_user(officer).action_confirm_receipt()
        with self.assertRaises(AccessError):
            request.with_user(receiver).action_fill_prepared_shipment()
        receipt_defaults = self.env['ff.stock.transfer.receive.wizard'].with_user(receiver).with_context(default_request_id=request.id).default_get(['request_id', 'line_ids'])
        self.assertEqual(receipt_defaults['line_ids'][0][2]['expected_qty'], 3)
        self.assertEqual(receipt_defaults['line_ids'][0][2]['quantity'], 0)
        Receive = self.env['ff.stock.transfer.receive.wizard'].with_user(receiver).with_context(default_request_id=request.id)
        # Form.save mimics the mandatory-field checks before an Odoo object button.
        form = Form(Receive)
        receipt_wizard = form.save()
        self.assertFalse(receipt_wizard.discrepancy_reason)
        receipt_wizard.action_fill_receipt()
        self.assertEqual(receipt_wizard.line_ids.quantity, 3)
        self.assertFalse(receipt_wizard.has_difference)
        self.assertFalse(receipt_wizard.discrepancy_reason)
        self.assertFalse(request.sudo().activity_search([ship_type]))
        self.assertEqual(set(request.sudo().activity_search([receive_type]).user_id.ids), {receiver.id, requester.id})
        self.assertTrue(all('Receive partial shipment' in a.summary for a in request.sudo().activity_search([receive_type])))
        self.assertFalse(self.env['mail.message'].sudo().search_count([
            ('model', '=', request._name), ('res_id', '=', request.id), ('partner_ids', 'in', [requester.partner_id.id]),
            ('message_type', '=', 'user_notification'), ('subject', '=', 'Stock transfer shipped')]))
        self.assertTrue(request.has_discrepancy)
        self.assertTrue(request.sudo().activity_ids.filtered(lambda activity: activity.user_id == receiver))

        with self.assertRaisesRegex(ValidationError, 'reason when the received quantities differ'):
            request.with_user(receiver)._receive_quantities({product: 2})
        receipt = request.with_user(receiver)._receive_quantities(
            {product: 2}, 'One unit was missing at the branch.'
        )
        request.invalidate_recordset()
        self.assertEqual(receipt.state, 'done')
        self.assertEqual(request.state, 'receipt_discrepancy')
        self.assertEqual(request.total_received_qty, 2)
        self.assertEqual(request.pending_receipt_qty, 1)
        self.env.flush_all()
        balance = self.env['ff.stock.balance.report'].with_user(receiver).search(balance_domain)
        self.assertEqual(balance.in_transit_qty, 1)
        self.assertEqual(balance.on_hand_qty, 2)
        discrepancy_reviewers = request.sudo().activity_search(
            ['ff_stock_transfer_request.activity_transfer_discrepancy']
        ).user_id
        expected_discrepancy_reviewers = set(request._transfer_managers().ids) | {officer.id}
        self.assertEqual(set(discrepancy_reviewers.ids), expected_discrepancy_reviewers)
        self.assertTrue(all('Confirm remaining receipt' in a.summary for a in request.sudo().activity_search([receive_type])))
        self.assertTrue(request.has_discrepancy)
        self.assertEqual(request.receipt_discrepancy_reason, 'One unit was missing at the branch.')
        request.with_user(requester)._receive_quantities({product: 1})
        request.invalidate_recordset()
        self.assertEqual(request.state, 'completed')
        self.assertEqual(request.pending_receipt_qty, 0)
        self.env.flush_all()
        balance = self.env['ff.stock.balance.report'].with_user(receiver).search(balance_domain)
        self.assertEqual(balance.in_transit_qty, 0)
        self.assertEqual(balance.on_hand_qty, 3)
        self.assertTrue(request.with_user(requester).has_unshipped_qty)
        self.assertEqual(request.with_user(requester).next_step, 'Closed - some quantities not shipped')
        self.env.flush_all()
        report.invalidate_recordset()
        self.assertEqual(report.completed_count, 1)
        self.assertEqual(report.open_count, 0)
        self.assertEqual(report.in_transit_count, 0)
        self.assertAlmostEqual(report.receipt_rate, 100.0)
        self.assertFalse(request.sudo().activity_search([receive_type, 'ff_stock_transfer_request.activity_transfer_discrepancy']))
        action = request.with_user(requester).action_request_remaining()
        child = self.env[request._name].browse(action['res_id'])
        self.assertEqual(child.line_ids.requested_qty, 2)
        self.assertEqual(child.state, 'draft')
        self.assertEqual(request.with_user(requester).action_request_remaining()['res_id'], child.id)
        self.assertTrue(request.transit_location_id)
        self.assertEqual(shipment.location_dest_id, request.transit_location_id)
        self.assertEqual(receipt.location_id, request.transit_location_id)

    def test_warehouse_officer_can_decline_only_with_a_reason(self):
        company = self.env.company
        source = self.env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
        company.ff_transfer_request_main_warehouse_id = source
        destination = self.env['stock.warehouse'].create({
            'name': 'Decline Test Destination', 'code': 'DTD', 'company_id': company.id,
        })
        requester = self.env['res.users'].create({
            'name': 'Decline Requester', 'login': 'decline-requester',
            'company_id': company.id, 'company_ids': [Command.set([company.id])],
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('ff_stock_transfer_request.group_transfer_request_user').id,
            ])],
        })
        officer = self.env['res.users'].create({
            'name': 'Decline Officer', 'login': 'decline-officer',
            'company_id': company.id, 'company_ids': [Command.set([company.id])],
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('ff_stock_transfer_request.group_transfer_request_user').id,
            ])],
        })
        officer.with_company(company).property_warehouse_id = source
        receiver = self.env['res.users'].create({
            'name': 'Decline Receiver', 'login': 'decline-receiver',
            'company_id': company.id, 'company_ids': [Command.set([company.id])],
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('ff_stock_transfer_request.group_transfer_request_user').id,
            ])],
        })
        pos = self._assign_warehouse(destination, 'Decline Test POS', requester, receiver)
        product = self.env['product.product'].create({
            'name': 'Decline Transfer Test Product', 'is_storable': True,
        })
        request = self.env['ff.stock.transfer.request'].with_user(requester).create({
            'company_id': company.id, 'source_warehouse_id': source.id, 'destination_warehouse_id': pos.id,
            'line_ids': [Command.create({
                'product_id': product.id, 'uom_id': product.uom_id.id, 'requested_qty': 1,
            })],
        })
        request.with_user(requester).action_submit()
        with self.assertRaisesRegex(ValidationError, 'reason is required'):
            request.with_user(officer).action_decline(' ')
        request.with_user(officer).action_decline('The product is temporarily unavailable.')
        request.invalidate_recordset()
        self.assertEqual(request.state, 'declined')
        self.assertEqual(request.decline_reason, 'The product is temporarily unavailable.')

    def test_transfer_manager_can_open_workflow_actions_and_wizards(self):
        company = self.env.company
        source = self.env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
        company.ff_transfer_request_main_warehouse_id = source
        destination = self.env['stock.warehouse'].create({
            'name': 'Manager Access Destination', 'code': 'MAD', 'company_id': company.id,
        })
        manager = self.env['res.users'].create({
            'name': 'Transfer Workflow Manager', 'login': 'transfer-workflow-manager',
            'company_id': company.id, 'company_ids': [Command.set([company.id])],
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('ff_stock_transfer_request.group_transfer_request_manager').id,
            ])],
        })
        requester = self.env['res.users'].create({
            'name': 'Manager Access Requester', 'login': 'manager-access-requester',
            'company_id': company.id, 'company_ids': [Command.set([company.id])],
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('ff_stock_transfer_request.group_transfer_request_user').id,
            ])],
        })
        pos = self._assign_warehouse(destination, 'Manager Access POS', requesters=requester)
        product = self.env['product.product'].create({
            'name': 'Manager Access Test Product', 'is_storable': True,
        })
        request = self.env['ff.stock.transfer.request'].with_user(requester).create({
            'company_id': company.id, 'source_warehouse_id': source.id, 'destination_warehouse_id': pos.id,
            'line_ids': [Command.create({
                'product_id': product.id, 'uom_id': product.uom_id.id, 'requested_qty': 1,
            })],
        })
        request.with_user(requester).action_submit()

        manager_request = request.with_user(manager)
        self.assertEqual(manager_request.action_prepare_ship()['res_model'], 'ff.stock.transfer.ship.wizard')
        self.assertEqual(manager_request.action_open_decline_wizard()['res_model'], 'ff.stock.transfer.decline.wizard')
        for model in (
            'ff.stock.transfer.ship.wizard', 'ff.stock.transfer.ship.wizard.line',
            'ff.stock.transfer.decline.wizard', 'ff.stock.transfer.receive.wizard',
            'ff.stock.transfer.receive.wizard.line',
        ):
            self.assertTrue(self.env[model].with_user(manager).has_access('create'), model)

    def test_shipment_above_available_stock_is_rejected_before_creating_picking(self):
        company = self.env.company
        source = self.env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
        company.ff_transfer_request_main_warehouse_id = source
        destination = self.env['stock.warehouse'].create({
            'name': 'Insufficient Stock Destination', 'code': 'ISD', 'company_id': company.id,
        })
        manager = self.env['res.users'].create({
            'name': 'Insufficient Stock Manager', 'login': 'insufficient-stock-manager',
            'company_id': company.id, 'company_ids': [Command.set([company.id])],
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('ff_stock_transfer_request.group_transfer_request_manager').id,
            ])],
        })
        requester = self.env['res.users'].create({
            'name': 'Insufficient Stock Requester', 'login': 'insufficient-stock-requester',
            'company_id': company.id, 'company_ids': [Command.set([company.id])],
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('ff_stock_transfer_request.group_transfer_request_user').id,
            ])],
        })
        pos = self._assign_warehouse(destination, 'Insufficient Stock POS', requesters=requester)
        product = self.env['product.product'].create({
            'name': 'Insufficient Stock Test Product', 'is_storable': True,
        })
        self.env['stock.quant']._update_available_quantity(product, source.lot_stock_id, 1)
        request = self.env['ff.stock.transfer.request'].with_user(requester).create({
            'company_id': company.id, 'source_warehouse_id': source.id, 'destination_warehouse_id': pos.id,
            'line_ids': [Command.create({
                'product_id': product.id, 'uom_id': product.uom_id.id, 'requested_qty': 5,
            })],
        })
        request.with_user(requester).action_submit()

        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([('name', '=', 'ff_stock_transfer_request')])._update_translations(['ar_001'])
        # Check live metadata, selections and newly localized field labels,
        # not just the presence of terms in the PO file.
        arabic = request.with_context(lang='ar_001')
        meta = arabic.fields_get(['state', 'received_by', 'next_step'])
        self.assertRegex(meta['received_by']['string'], r'[\u0600-\u06ff]')
        self.assertRegex(meta['next_step']['string'], r'[\u0600-\u06ff]')
        self.assertRegex(dict(meta['state']['selection'])['submitted'], r'[\u0600-\u06ff]')
        self.assertRegex(self.env.ref('ff_stock_transfer_request.group_transfer_request_user').with_context(lang='ar_001').name, r'[\u0600-\u06ff]')
        self.assertRegex(self.env['ff.stock.transfer.performance.report'].with_context(lang='ar_001').fields_get(['destination_warehouse_id'])['destination_warehouse_id']['string'], r'[\u0600-\u06ff]')
        with self.assertRaisesRegex(ValidationError, 'المتاح'):
            request.with_user(manager).with_context(lang='ar_001')._ship_quantities({product: 5})
        self.assertFalse(request.sudo().picking_ids)

    def test_standard_transfer_menus_preserve_native_stock_access(self):
        company = self.env.company
        transfer_user = self.env['res.users'].create({
            'name': 'Transfer Menu User', 'login': 'transfer-menu-user',
            'company_id': company.id, 'company_ids': [Command.set([company.id])],
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('stock.group_stock_user').id,
                self.env.ref('ff_stock_transfer_request.group_transfer_request_user').id,
            ])],
        })
        stock_user = self.env['res.users'].create({
            'name': 'Regular Stock User', 'login': 'regular-stock-user',
            'company_id': company.id, 'company_ids': [Command.set([company.id])],
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('stock.group_stock_user').id,
            ])],
        })
        transfer_menu = self.env.ref('stock.menu_stock_transfers')
        Menu = self.env['ir.ui.menu']
        self.assertIn(transfer_menu.id, Menu.with_user(transfer_user)._visible_menu_ids())
        self.assertIn(transfer_menu.id, Menu.with_user(stock_user)._visible_menu_ids())
        for user in (transfer_user, stock_user):
            self.assertNotIn(self.env.ref('stock.int_picking').id, Menu.with_user(user)._visible_menu_ids())
            self.assertIn(self.env.ref('stock.in_picking').id, Menu.with_user(user)._visible_menu_ids())
            self.assertIn(self.env.ref('stock.out_picking').id, Menu.with_user(user)._visible_menu_ids())

    def test_stock_balance_report_is_warehouse_scoped_and_read_only(self):
        company = self.env.company
        source = self.env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
        company.ff_transfer_request_main_warehouse_id = source
        branch = self.env['stock.warehouse'].create({
            'name': 'Balance Branch', 'code': 'BLB', 'company_id': company.id,
        })
        other = self.env['stock.warehouse'].create({
            'name': 'Unassigned Balance Branch', 'code': 'UBB', 'company_id': company.id,
        })
        def make_user(login, role, warehouse=None):
            user = self.env['res.users'].create({
                'name': login, 'login': login, 'company_id': company.id,
                'company_ids': [Command.set([company.id])],
                'group_ids': [Command.set([self.env.ref('base.group_user').id,
                    self.env.ref('ff_stock_transfer_request.group_transfer_request_' + role).id])],
            })
            if warehouse:
                user.with_company(company).property_warehouse_id = warehouse
            return user
        officer = make_user('balance-officer', 'user', source)
        employee = make_user('balance-employee', 'user', branch)
        employee.sudo().write({'ff_transfer_warehouse_ids': [Command.set([branch.id, source.id])]})
        unassigned = make_user('balance-unassigned', 'user')
        manager = make_user('balance-manager', 'manager')
        product = self.env['product.product'].create({
            'name': 'Balance Product', 'is_storable': True, 'default_code': 'BAL-001', 'barcode': '990000000001',
        })
        shelf = self.env['stock.location'].create({
            'name': 'Balance Shelf', 'location_id': branch.lot_stock_id.id,
            'usage': 'internal', 'company_id': company.id,
        })
        Quant = self.env['stock.quant']
        Quant._update_available_quantity(product, source.lot_stock_id, 100)
        Quant._update_available_quantity(product, branch.lot_stock_id, 20)
        Quant._update_available_quantity(product, other.lot_stock_id, 7)
        Quant._update_available_quantity(product, shelf, 5)
        Quant._update_reserved_quantity(product, branch.lot_stock_id, 3)
        self.env.flush_all()
        Report = self.env['ff.stock.balance.report']
        domain = [('product_id', '=', product.id)]
        employee_rows = Report.with_user(employee).search(domain)
        self.assertEqual(set(employee_rows.warehouse_id.ids), {source.id, branch.id})
        branch_row = employee_rows.filtered(lambda row: row.warehouse_id == branch)
        self.assertEqual(branch_row.warehouse_id, branch)
        self.assertEqual(branch_row.on_hand_qty, 25)
        self.assertEqual(branch_row.reserved_qty, 3)
        self.assertEqual(branch_row.available_qty, 22)
        self.assertEqual(branch_row.default_code, 'BAL-001')
        self.assertEqual(branch_row.barcode, '990000000001')
        self.assertEqual(branch_row.uom_id, product.uom_id)
        source_row = Report.with_user(officer).search(domain)
        self.assertEqual(source_row.warehouse_id, source)
        self.assertEqual(source_row.on_hand_qty, 100)
        employee_source_row = employee_rows.filtered(lambda row: row.warehouse_id == source)
        self.assertEqual(employee_source_row.on_hand_qty, 100)
        self.assertEqual(set(Report.with_user(manager).search(domain).warehouse_id.ids),
                         set(self.env['stock.warehouse'].search([
                             ('company_id', '=', company.id), ('active', '=', True)]).ids))
        self.assertFalse(Report.with_user(unassigned).search(domain))
        self.assertFalse(Report.with_user(employee).search(domain + [('warehouse_id', '=', other.id)]))
        other_row = Report.sudo().search(domain + [('warehouse_id', '=', other.id)])
        with self.assertRaises(AccessError):
            other_row.with_user(employee).read(['on_hand_qty'])
        with self.assertRaises(AccessError):
            branch_row.write({'on_hand_qty': 999})
        with self.assertRaises(AccessError):
            branch_row.unlink()
        with self.assertRaises(AccessError):
            Report.with_user(employee).create({'warehouse_id': branch.id, 'product_id': product.id})
        self.assertEqual(Report.with_user(employee).search_count([('barcode', '=', '990000000001')]), 2)
        # Respect the standard export permission; do not grant it implicitly.
        with self.assertRaises(UserError):
            branch_row.export_data(['on_hand_qty', 'available_qty'])
        employee.write({'group_ids': [Command.link(self.env.ref('base.group_allow_export').id)]})
        exported = branch_row.export_data(['on_hand_qty', 'available_qty'])
        with self.assertRaises(AccessError):
            other_row.with_user(employee).export_data(['on_hand_qty'])
        self.assertEqual(exported['datas'], [[25.0, 22.0]])
        employee.sudo().write({'ff_transfer_warehouse_ids': [Command.set([source.id])]})
        reassigned = Report.with_user(employee).search(domain)
        self.assertEqual(reassigned.warehouse_id, source)
        self.assertEqual(reassigned.on_hand_qty, 100)
        self.assertFalse(Report.with_user(employee).search(domain + [('warehouse_id', '=', branch.id)]))
        with self.assertRaises(AccessError):
            branch_row.read(['on_hand_qty'])
        with self.assertRaises(AccessError):
            branch_row.export_data(['on_hand_qty'])
        self.assertEqual(reassigned.with_user(employee).read(['on_hand_qty'])[0]['on_hand_qty'], 100)
        employee.sudo().write({'ff_transfer_warehouse_ids': [Command.clear()]})
        employee.with_company(company).property_warehouse_id = False
        self.assertFalse(Report.with_user(employee).search(domain))
        with self.assertRaises(AccessError):
            source_row.with_user(employee).read(['on_hand_qty'])

    def test_create_request_from_selected_stock_balances(self):
        company = self.env.company
        main = self.env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
        company.ff_transfer_request_main_warehouse_id = main
        branch = self.env['stock.warehouse'].create({
            'name': 'Selected Balance Branch', 'code': 'SBB', 'company_id': company.id,
        })
        other = self.env['stock.warehouse'].create({
            'name': 'Other Balance Branch', 'code': 'OBB', 'company_id': company.id,
        })
        def make_user(login, role, warehouse):
            user = self.env['res.users'].create({
                'name': login, 'login': login, 'company_id': company.id,
                'company_ids': [Command.set([company.id])],
                'group_ids': [Command.set([self.env.ref('base.group_user').id,
                    self.env.ref('ff_stock_transfer_request.group_transfer_request_' + role).id])],
            })
            if warehouse:
                user.with_company(company).property_warehouse_id = warehouse
            return user
        employee = make_user('selection-employee', 'user', branch)
        officer = make_user('selection-officer', 'user', main)
        manager = make_user('selection-manager', 'manager', False)
        negative, positive, archived = self.env['product.product'].create([
            {'name': 'Selection Shortage', 'is_storable': True},
            {'name': 'Selection Positive', 'is_storable': True},
            {'name': 'Selection Archived', 'is_storable': True},
        ])
        Quant = self.env['stock.quant']
        Quant._update_available_quantity(negative, branch.lot_stock_id, -6)
        Quant._update_available_quantity(positive, branch.lot_stock_id, 10)
        Quant._update_available_quantity(archived, branch.lot_stock_id, 2)
        Quant._update_available_quantity(negative, main.lot_stock_id, 20)
        Quant._update_available_quantity(negative, other.lot_stock_id, 1)
        Report = self.env['ff.stock.balance.report']
        Request = self.env['ff.stock.transfer.request']
        rows = Report.with_user(employee).search([('product_id', 'in', [negative.id, positive.id])])
        self.assertEqual(len(rows), 2)
        action = self.env.ref('ff_stock_transfer_request.action_create_request_from_stock_balances')
        bindings = self.env['ir.actions.actions'].with_user(employee).get_bindings(Report._name)
        self.assertIn(action.id, [a['id'] for a in bindings.get('action', [])])
        before = Request.search_count([])
        result = action.with_user(employee).with_context(
            active_model=Report._name, active_ids=rows.ids, active_id=rows.ids[0],
            default_state='completed', default_destination_warehouse_id=other.id,
        ).run()
        self.assertEqual(result['res_model'], Request._name)
        self.assertEqual(result['view_mode'], 'form')
        draft = Request.with_user(employee).browse(result['res_id'])
        self.assertEqual(Request.search_count([]), before + 1)
        self.assertEqual(draft.state, 'draft')
        self.assertTrue(draft.can_edit)
        self.assertEqual(draft.user_id, employee)
        self.assertEqual(draft.source_warehouse_id, main)
        self.assertEqual(draft.destination_warehouse_id, branch)
        self.assertEqual({line.product_id.id: line.requested_qty for line in draft.line_ids}, {negative.id: 6, positive.id: 1})
        self.assertTrue(all(line.uom_id == line.product_id.uom_id for line in draft.line_ids))
        self.assertFalse(draft.sudo().picking_ids)
        draft.line_ids.filtered(lambda line: line.product_id == negative).requested_qty = 8
        self.assertEqual(draft.state, 'draft')
        self.assertEqual(Report.with_user(employee).search([('product_id', '=', negative.id)]).on_hand_qty, -6)

        foreign_row = Report.search([('warehouse_id', '=', other.id), ('product_id', '=', negative.id)])
        main_row = Report.search([('warehouse_id', '=', main.id), ('product_id', '=', negative.id)])
        with self.assertRaises(AccessError):
            action.with_user(employee).with_context(active_model=Report._name, active_ids=rows.ids + foreign_row.ids).run()
        with self.assertRaisesRegex(UserError, 'one warehouse'):
            (rows.sudo() | foreign_row).with_user(manager).action_create_transfer_request()
        self.env['ff.transfer.supply.route'].create({
            'company_id': company.id, 'destination_id': main.id,
            'source_ids': [Command.set([branch.id])], 'default_source_id': branch.id,
        })
        main_result = main_row.with_user(officer).action_create_transfer_request()
        main_draft = Request.with_user(officer).browse(main_result['res_id'])
        self.assertEqual(main_draft.destination_warehouse_id, main)
        self.assertNotEqual(main_draft.source_warehouse_id, main)
        with self.assertRaisesRegex(UserError, 'Select at least one'):
            Report.with_user(employee).action_create_transfer_request()
        archived_row = Report.with_user(employee).search([('product_id', '=', archived.id)])
        archived.active = False
        with self.assertRaises(AccessError):
            archived_row.action_create_transfer_request()
        self.assertEqual(Request.search_count([]), before + 2)
        manager_result = rows.with_user(manager).action_create_transfer_request()
        manager_draft = Request.with_user(manager).browse(manager_result['res_id'])
        self.assertEqual(manager_draft.destination_warehouse_id, branch)
        self.assertEqual(manager_draft.user_id, manager)
        self.assertEqual(manager_draft.state, 'draft')
        self.assertIn(other, manager_draft.allowed_warehouse_ids)
        # Managers can redirect a draft to any active warehouse in the same
        # company. The route validator still chooses/validates its source.
        manager_draft.write({'destination_warehouse_id': other.id})
        self.assertEqual(manager_draft.destination_warehouse_id, other)
        self.assertEqual(manager_draft.source_warehouse_id, main)

    def test_manual_interwarehouse_transfer_guard_preserves_native_routes(self):
        company = self.env.company
        source = self.env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
        company.ff_transfer_request_main_warehouse_id = source
        destination = self.env['stock.warehouse'].create({
            'name': 'Guard Destination', 'code': 'GDT', 'company_id': company.id,
        })
        user = self.env['res.users'].create({
            'name': 'Guard Inventory User', 'login': 'guard-inventory-user',
            'company_id': company.id, 'company_ids': [Command.set([company.id])],
            'group_ids': [Command.set([self.env.ref('base.group_user').id,
                                       self.env.ref('stock.group_stock_user').id])],
        })
        product = self.env['product.product'].create({'name': 'Guard Product', 'is_storable': True})
        Picking = self.env['stock.picking'].with_user(user)
        Move = self.env['stock.move'].with_user(user)
        vals = {'picking_type_id': source.int_type_id.id,
                'location_id': source.lot_stock_id.id, 'location_dest_id': destination.lot_stock_id.id}
        with self.assertRaisesRegex(UserError, 'Create a stock transfer request'), self.env.cr.savepoint():
            Picking.create(vals)
        move_vals = dict(vals, company_id=company.id, product_id=product.id,
                         product_uom_qty=1, uom_id=product.uom_id.id)
        with self.assertRaisesRegex(UserError, 'Create a stock transfer request'), self.env.cr.savepoint():
            Move.create(move_vals)
        # A legacy manual draft must not become a bypass after installation.
        legacy = Picking.sudo().create(dict(vals, move_ids=[Command.create(move_vals)]))
        with self.assertRaisesRegex(UserError, 'Create a stock transfer request'), self.env.cr.savepoint():
            legacy.with_user(user).button_validate()
        # Ordinary operations inside a warehouse remain available.
        shelf = self.env['stock.location'].create({
            'name': 'Guard Shelf', 'location_id': source.lot_stock_id.id,
            'usage': 'internal', 'company_id': company.id,
        })
        same = Picking.create(dict(vals, location_dest_id=shelf.id))
        self.assertTrue(same)
        with self.assertRaisesRegex(UserError, 'Create a stock transfer request'), self.env.cr.savepoint():
            same.write({'location_dest_id': destination.lot_stock_id.id})
        route = self.env['stock.route'].create({'name': 'Guard Automatic Route', 'company_id': company.id})
        rule = self.env['stock.rule'].create({
            'name': 'Guard Pull', 'route_id': route.id, 'company_id': company.id,
            'action': 'pull', 'location_src_id': source.lot_stock_id.id,
            'location_dest_id': destination.lot_stock_id.id,
            'location_dest_from_rule': True, 'picking_type_id': source.int_type_id.id,
            'procure_method': 'make_to_stock',
        })
        # A user cannot pass rule_id on a manually created cross-warehouse move.
        with self.assertRaisesRegex(UserError, 'Create a stock transfer request'), self.env.cr.savepoint():
            Move.create(dict(move_vals, rule_id=rule.id))
        self.env['stock.quant']._update_available_quantity(product, source.lot_stock_id, 3)
        Rule = self.env['stock.rule']
        procurement = Rule.Procurement(product, 1, product.uom_id, destination.lot_stock_id,
                                       'Guard Pull', 'Guard Pull', company,
                                       {'date_planned': fields.Datetime.now()})
        Rule._run_pull([(procurement, rule)])
        automatic = self.env['stock.move'].search([('rule_id', '=', rule.id), ('product_id', '=', product.id)], limit=1)
        self.assertTrue(automatic.picking_id)
        automatic.picking_id.action_assign()
        automatic.picked = True
        automatic.picking_id.with_user(user).button_validate()
        self.assertEqual(automatic.state, 'done')
        action = self.env.ref('stock.stock_picking_type_action').with_user(user)._get_action_dict()
        self.assertIn('not in', action['domain'])
        self.assertIn(str(source.int_type_id.id), action['domain'])

    def test_tracked_receipt_selects_exact_shipped_lot(self):
        company = self.env.company
        source = self.env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
        company.ff_transfer_request_main_warehouse_id = source
        destination = self.env['stock.warehouse'].create({
            'name': 'Tracked Transfer Destination', 'code': 'TTD', 'company_id': company.id,
        })
        pos = self._assign_warehouse(destination, 'Tracked Transfer POS')
        product = self.env['product.product'].create({
            'name': 'Tracked Transfer Product', 'is_storable': True, 'tracking': 'lot',
        })
        lots = self.env['stock.lot'].create([
            {'name': 'TRANSFER-LOT-A', 'product_id': product.id, 'company_id': company.id},
            {'name': 'TRANSFER-LOT-B', 'product_id': product.id, 'company_id': company.id},
        ])
        for lot in lots:
            self.env['stock.quant']._update_available_quantity(product, source.lot_stock_id, 1, lot_id=lot)
        request = self.env['ff.stock.transfer.request'].sudo().create({
            'company_id': company.id, 'destination_warehouse_id': pos.id,
            'line_ids': [Command.create({
                'product_id': product.id, 'uom_id': product.uom_id.id, 'requested_qty': 2,
            })],
        })
        request.action_submit()
        request.line_ids.prepared_ship_qty = 2
        action = request.action_ship_prepared()
        self.assertEqual(action['res_model'], 'ff.stock.transfer.ship.wizard')
        wizard = self.env[action['res_model']].with_context(**action['context']).create({})
        self.assertEqual(sum(wizard.line_ids.mapped('quantity')), 2)
        self.assertEqual(set(wizard.line_ids.mapped('lot_key')), set(lots.ids))
        wizard.action_ship()
        shipment = request.outgoing_picking_ids
        self.assertEqual(set(shipment.move_line_ids.lot_id.ids), set(lots.ids))
        first = request._receive_quantities({product: 1}, 'Second lot not yet received.',
                                            {(product.id, lots[1].id): 1})
        self.assertEqual(first.move_line_ids.lot_id, lots[1])
        self.assertEqual(request.state, 'receipt_discrepancy')
        second = request._receive_quantities({product: 1}, lot_quantities={(product.id, lots[0].id): 1})
        self.assertEqual(second.move_line_ids.lot_id, lots[0])
        self.assertEqual(request.state, 'completed')

    def test_discrepancy_return_and_loss_are_explicit(self):
        company = self.env.company
        source = self.env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
        company.ff_transfer_request_main_warehouse_id = source
        destination = self.env['stock.warehouse'].create({
            'name': 'Settlement Destination', 'code': 'STD', 'company_id': company.id,
        })
        pos = self._assign_warehouse(destination, 'Settlement POS')
        receiver = self.env['res.users'].create({
            'name': 'Settlement Branch User', 'login': 'settlement-branch-user',
            'company_id': company.id, 'company_ids': [Command.set([company.id])],
            'group_ids': [Command.set([self.env.ref('base.group_user').id,
                self.env.ref('ff_stock_transfer_request.group_transfer_request_user').id])],
        })
        self._assign_warehouse(pos, receivers=receiver)
        shipper = self.env['res.users'].create({
            'name': 'Settlement Source User', 'login': 'settlement-source-user',
            'company_id': company.id, 'company_ids': [Command.set([company.id])],
            'group_ids': [Command.set([self.env.ref('base.group_user').id,
                self.env.ref('ff_stock_transfer_request.group_transfer_request_user').id])],
        })
        self._assign_warehouse(source, receivers=shipper)
        Account = self.env['account.account'].with_company(company)
        loss_account = Account.create({'name': 'Transfer Loss Test', 'code': 'FFLOSS01', 'account_type': 'expense'})
        stock_account = Account.create({'name': 'Transfer Stock Test', 'code': 'FFSTOCK01', 'account_type': 'asset_current'})
        journal = self.env['account.journal'].with_company(company).create({
            'name': 'Transfer Stock Journal', 'code': 'FFST', 'type': 'general', 'company_id': company.id,
        })
        company.write({'account_stock_valuation_id': stock_account.id, 'account_stock_journal_id': journal.id})
        category = self.env['product.category'].create({'name': 'Settlement Test Category'})
        category.with_company(company).write({
            'property_valuation': 'real_time', 'property_cost_method': 'standard',
            'property_stock_valuation_account_id': stock_account.id,
        })
        product = self.env['product.product'].create({
            'name': 'Settlement Product', 'is_storable': True, 'categ_id': category.id, 'standard_price': 10,
        })
        self.env['stock.quant']._update_available_quantity(product, source.lot_stock_id, 5)
        request = self.env['ff.stock.transfer.request'].sudo().create({
            'company_id': company.id, 'destination_warehouse_id': pos.id,
            'line_ids': [Command.create({
                'product_id': product.id, 'uom_id': product.uom_id.id, 'requested_qty': 5,
            })],
        })
        request.action_submit()
        request._ship_quantities({product: 5})
        request._receive_quantities({product: 2}, 'Three units not received.')
        self.assertEqual(request.pending_receipt_qty, 3)
        balances = self.env['ff.stock.balance.report']
        domain = [('warehouse_id', '=', destination.id), ('product_id', '=', product.id)]
        branch_balance = balances.search(domain)
        self.assertEqual(branch_balance.in_transit_qty, 3)
        self.assertEqual(branch_balance.on_hand_qty, 2)
        with self.assertRaises(ValidationError):
            request._settle_discrepancy({product: 1}, {}, 'return', '')
        receiver_request = request.with_user(receiver)
        self.assertTrue(receiver_request.can_settle)
        settlement_action = receiver_request.action_open_settlement()
        Wizard = self.env[settlement_action['res_model']].with_user(receiver).with_context(**settlement_action['context'])
        self.assertEqual(Wizard._selection_resolution(), [('return', 'Return to Source')])
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            receiver_request._settle_discrepancy({product: 1}, {}, 'loss', 'Not manager approved.')
        shipper_request = request.with_user(shipper)
        self.assertTrue(shipper_request.can_settle)
        shipper_action = shipper_request.action_open_settlement()
        ShipperWizard = self.env[shipper_action['res_model']].with_user(shipper).with_context(**shipper_action['context'])
        self.assertEqual(ShipperWizard._selection_resolution(), [('return', 'Return to Source')])
        form = Form(ShipperWizard, view='ff_stock_transfer_request.view_transfer_settlement_wizard_form')
        self.assertEqual(form.resolution, 'return')
        form.discrepancy_reason = 'Returned unopened.'
        with form.line_ids.edit(0) as line:
            line.quantity = 1
        form.save().action_receive()
        request.invalidate_recordset()
        self.assertEqual(request.line_ids.settled_return_qty, 1)
        self.assertEqual(request.pending_receipt_qty, 2)
        self.assertEqual(balances.search(domain).in_transit_qty, 2)
        with self.assertRaisesRegex(ValidationError, 'Configure an active transfer loss expense account'), self.env.cr.savepoint():
            request._settle_discrepancy({product: 2}, {}, 'loss', 'Missing account.')
        self.assertEqual(request.pending_receipt_qty, 2)
        company.ff_transfer_loss_account_id = loss_account
        settlement_manager = self.env['res.users'].create({
            'name': 'Settlement Accounting Manager', 'login': 'settlement-accounting-manager',
            'company_id': company.id, 'company_ids': [Command.set([company.id])],
            'group_ids': [Command.set([self.env.ref('base.group_user').id,
                self.env.ref('ff_stock_transfer_request.group_transfer_request_manager').id])],
        })
        settlement_action = request.with_user(settlement_manager).action_open_settlement()
        self.assertEqual(settlement_action['views'][0][0], self.env.ref('ff_stock_transfer_request.view_transfer_settlement_wizard_form').id)
        Wizard = self.env[settlement_action['res_model']].with_user(settlement_manager).with_context(**settlement_action['context'])
        self.assertEqual(set(k for k, _label in Wizard._selection_resolution()), {'return', 'loss'})
        form = Form(Wizard, view='ff_stock_transfer_request.view_transfer_settlement_wizard_form')
        self.assertEqual(form.resolution, 'return')
        with self.assertRaisesRegex(AssertionError, 'discrepancy_reason is a required field'):
            form.save()
        form.resolution = 'loss'
        form.discrepancy_reason = 'Approved shortage after investigation.'
        with form.line_ids.edit(0) as line:
            line.quantity = 2
        wizard = form.save()
        wizard.action_receive()
        self.assertEqual(request.line_ids.settled_loss_qty, 2)
        self.assertEqual(request.pending_receipt_qty, 0)
        self.assertEqual(request.state, 'completed')
        self.assertTrue(request.loss_move_ids.is_scrap)
        self.assertEqual(request.loss_move_ids.state, 'done')
        loss = request.loss_move_ids
        self.assertEqual(loss.location_dest_id.valuation_account_id, loss_account)
        self.assertEqual(loss.account_move_id.state, 'posted')
        self.assertEqual(sum(loss.account_move_id.line_ids.filtered(lambda l: l.account_id == loss_account).mapped('balance')), 20)
        self.assertEqual(sum(loss.account_move_id.line_ids.filtered(lambda l: l.account_id == stock_account).mapped('balance')), -20)
        self.assertEqual(loss.value, -20)
        old_location = loss.location_dest_id
        second_account = Account.create({'name': 'New Transfer Loss Test', 'code': 'FFLOSS02', 'account_type': 'expense'})
        company.ff_transfer_loss_account_id = second_account
        new_location = company._ff_get_loss_location()
        self.assertNotEqual(old_location, new_location)
        self.assertEqual(old_location.valuation_account_id, loss_account)
        self.assertEqual(new_location.valuation_account_id, second_account)
        self.assertEqual(balances.search(domain).in_transit_qty, 0)
        self.assertEqual(balances.search(domain).on_hand_qty, 2)
        self.assertEqual(balances.search([('warehouse_id', '=', source.id), ('product_id', '=', product.id)]).on_hand_qty, 1)

    def test_source_can_edit_and_remove_unshipped_lines_and_print(self):
        company = self.env.company
        source = self.env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
        company.ff_transfer_request_main_warehouse_id = source
        destination = self.env['stock.warehouse'].create({
            'name': 'Line Edit Destination', 'code': 'LED', 'company_id': company.id,
        })
        group = self.env.ref('ff_stock_transfer_request.group_transfer_request_user')
        def make_user(login, warehouse):
            user = self.env['res.users'].create({
                'name': login, 'login': login, 'company_id': company.id,
                'company_ids': [Command.set([company.id])],
                'group_ids': [Command.set([self.env.ref('base.group_user').id, group.id])],
            })
            user.with_company(company).property_warehouse_id = warehouse
            return user
        requester = make_user('line-edit-requester', destination)
        shipper = make_user('line-edit-shipper', source)
        products = self.env['product.product'].create([
            {'name': 'Line edit A', 'is_storable': True},
            {'name': 'Line edit B', 'is_storable': True},
        ])
        dozen_uom = self.env.ref('uom.product_uom_dozen')
        request = self.env['ff.stock.transfer.request'].with_user(requester).create({
            'company_id': company.id, 'source_warehouse_id': source.id,
            'destination_warehouse_id': destination.id,
            'line_ids': [Command.create({
                'product_id': product.id,
                'uom_id': (dozen_uom if product == products[0] else product.uom_id).id,
                'requested_qty': 5,
            }) for product in products],
        })
        request.with_user(requester).action_submit()
        first, second = request.line_ids
        with self.assertRaises((AccessError, UserError)):
            first.with_user(requester).write({'requested_qty': 3})
        first.with_user(shipper).write({'prepared_ship_qty': 2})
        request.with_user(shipper).write({'shipment_line_ids': [
            Command.update(first.id, {'requested_qty': 4}),
            Command.delete(second.id),
        ]})
        self.assertEqual(first.requested_qty, 4)
        self.assertEqual(first.prepared_ship_qty, 0)
        self.assertFalse(second.exists())
        html, _ = self.env['ir.actions.report']._render_qweb_html(
            'ff_stock_transfer_request.action_report_transfer_statement', request.ids)
        self.assertIn(b'Line edit A', html)
        self.assertIn(b'Requested Qty (Selected UoM)', html)
        self.assertIn(b'Stock UoM / Qty', html)
        self.assertIn(first.uom_id.display_name.encode(), html)
        self.assertIn(b'48.00', html)
        request.sudo().write({'state': 'completed'})
        with self.assertRaises((AccessError, UserError)):
            first.with_user(shipper).write({'requested_qty': 3})
        with self.assertRaises((AccessError, UserError)):
            first.with_user(shipper).unlink()
