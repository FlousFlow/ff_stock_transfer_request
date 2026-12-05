from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestStockTransferRequestSecurity(TransactionCase):
    def _create_pos(self, warehouse, name, requesters=None, receivers=None):
        company = warehouse.company_id
        bank_journal = self.env['account.journal'].search([
            ('company_id', '=', company.id), ('type', '=', 'bank'),
        ], limit=1)
        if not bank_journal:
            bank_journal = self.env['account.journal'].create({
                'name': 'Transfer Request Test Bank',
                'code': 'TRB',
                'type': 'bank',
                'company_id': company.id,
            })
        return self.env['pos.config'].create({
            'name': name,
            'company_id': company.id,
            'picking_type_id': warehouse.pos_type_id.id,
            'transfer_request_user_ids': [Command.set(requesters.ids)] if requesters else [],
            'transfer_request_receiver_ids': [Command.set(receivers.ids)] if receivers else [],
        })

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
        destination._create_missing_pos_picking_types()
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
        pos = self._create_pos(destination, "Transfer Request Test POS", requesters=user)
        product = self.env["product.product"].create({
            "name": "Transfer Request Test Product",
            "is_storable": True,
        })
        request = self.env["ff.stock.transfer.request"].create({
            "company_id": company.id,
            "user_id": user.id,
            "source_warehouse_id": source.id,
            "pos_config_id": pos.id,
            "line_ids": [Command.create({
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "requested_qty": 1,
            })],
        })
        self.assertEqual(request.with_user(user).allowed_pos_ids.ids, [pos.id])
        self.assertEqual(self.env['ff.stock.transfer.request'].with_user(user).default_get(['company_id', 'pos_config_id'])['pos_config_id'], pos.id)
        self.assertTrue(request.with_user(user).can_edit)
        action = self.env.ref('ff_stock_transfer_request.action_transfer_request_home').with_user(user).run()
        self.assertEqual(action['context']['search_default_my_requests'], 1)
        self.assertIn(product.uom_id, request.line_ids.allowed_uom_ids)
        other_pos = self._create_pos(destination, "Unauthorized Transfer Test POS")
        with self.assertRaises(AccessError):
            request.with_user(user).write({'pos_config_id': other_pos.id})
        other_source = self.env['stock.warehouse'].create({
            'name': 'Unauthorized Source Warehouse', 'code': 'USW', 'company_id': company.id,
        })
        with self.assertRaises(AccessError):
            request.with_user(user).write({'source_warehouse_id': other_source.id})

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

    def test_requester_cannot_choose_a_pos_they_are_not_assigned_to(self):
        company = self.env.company
        warehouse = self.env["stock.warehouse"].create({
            "name": "Unassigned Transfer Test Warehouse",
            "code": "UTW",
            "company_id": company.id,
        })
        self.env.company.ff_transfer_request_main_warehouse_id = self.env['stock.warehouse'].search(
            [('company_id', '=', self.env.company.id)], limit=1,
        )
        warehouse._create_missing_pos_picking_types()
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
        pos = self._create_pos(warehouse, "Unassigned Transfer Test POS")

        with self.assertRaises(AccessError):
            self.env["ff.stock.transfer.request"].with_user(user).create({
                "company_id": company.id,
                "pos_config_id": pos.id,
            })

    def test_partial_shipment_and_actual_receipt_use_native_stock_moves(self):
        company = self.env.company
        source = self.env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
        company.ff_transfer_request_main_warehouse_id = source
        destination = self.env['stock.warehouse'].create({
            'name': 'Partial Transfer Destination', 'code': 'PTD', 'company_id': company.id,
        })
        destination._create_missing_pos_picking_types()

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
            ['ff_stock_transfer_request.group_transfer_request_officer'],
        )
        self.assertTrue(officer.has_group('ff_stock_transfer_request.group_transfer_request_officer'))
        source.write({'transfer_request_officer_ids': [Command.link(officer.id)]})
        receiver = make_user(
            'Branch Receiver', 'partial-transfer-receiver',
            ['ff_stock_transfer_request.group_transfer_request_receiver'],
        )
        pos = self._create_pos(
            destination, 'Partial Transfer POS', requesters=requester, receivers=receiver,
        )
        product = self.env['product.product'].create({
            'name': 'Partial Transfer Test Product', 'is_storable': True,
        })
        self.env['stock.quant']._update_available_quantity(product, source.lot_stock_id, 10)
        request = self.env['ff.stock.transfer.request'].with_user(requester).create({
            'company_id': company.id,
            'source_warehouse_id': source.id,
            'pos_config_id': pos.id,
            'line_ids': [Command.create({
                'product_id': product.id, 'uom_id': product.uom_id.id, 'requested_qty': 5,
            })],
        })
        self.assertIn(officer, request._warehouse_officers())
        request.with_user(requester).action_submit()

        self.assertTrue(request.sudo().activity_ids.filtered(lambda activity: activity.user_id == officer))
        self.assertTrue(request.with_user(officer).can_ship)
        self.assertFalse(request.with_user(requester).can_ship)
        action = self.env.ref('ff_stock_transfer_request.action_transfer_request_home').with_user(officer).run()
        self.assertEqual(action['context']['search_default_awaiting_ship'], 1)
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
        shipment = request.with_user(officer)._ship_quantities({product: 3})
        request.invalidate_recordset()
        self.assertEqual(shipment.state, 'done')
        self.assertEqual(request.state, 'awaiting_receipt')
        self.assertEqual(request.total_shipped_qty, 3)
        self.assertEqual(request.pending_ship_qty, 2)
        self.assertTrue(request.with_user(receiver).can_receive)
        receipt_defaults = self.env['ff.stock.transfer.receive.wizard'].with_user(receiver).with_context(default_request_id=request.id).default_get(['request_id', 'line_ids'])
        self.assertEqual(receipt_defaults['line_ids'][0][2]['expected_qty'], 3)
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
        self.assertTrue(request.has_discrepancy)
        self.assertEqual(request.receipt_discrepancy_reason, 'One unit was missing at the branch.')
        request.with_user(receiver)._receive_quantities({product: 1})
        request.invalidate_recordset()
        self.assertEqual(request.state, 'completed')
        self.assertEqual(request.pending_receipt_qty, 0)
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
        destination._create_missing_pos_picking_types()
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
                self.env.ref('ff_stock_transfer_request.group_transfer_request_officer').id,
            ])],
        })
        source.write({'transfer_request_officer_ids': [Command.link(officer.id)]})
        receiver = self.env['res.users'].create({
            'name': 'Decline Receiver', 'login': 'decline-receiver',
            'company_id': company.id, 'company_ids': [Command.set([company.id])],
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('ff_stock_transfer_request.group_transfer_request_receiver').id,
            ])],
        })
        pos = self._create_pos(destination, 'Decline Test POS', requester, receiver)
        product = self.env['product.product'].create({
            'name': 'Decline Transfer Test Product', 'is_storable': True,
        })
        request = self.env['ff.stock.transfer.request'].with_user(requester).create({
            'company_id': company.id, 'source_warehouse_id': source.id, 'pos_config_id': pos.id,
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
        destination._create_missing_pos_picking_types()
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
        pos = self._create_pos(destination, 'Manager Access POS', requesters=requester)
        product = self.env['product.product'].create({
            'name': 'Manager Access Test Product', 'is_storable': True,
        })
        request = self.env['ff.stock.transfer.request'].with_user(requester).create({
            'company_id': company.id, 'source_warehouse_id': source.id, 'pos_config_id': pos.id,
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
        destination._create_missing_pos_picking_types()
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
        pos = self._create_pos(destination, 'Insufficient Stock POS', requesters=requester)
        product = self.env['product.product'].create({
            'name': 'Insufficient Stock Test Product', 'is_storable': True,
        })
        self.env['stock.quant']._update_available_quantity(product, source.lot_stock_id, 1)
        request = self.env['ff.stock.transfer.request'].with_user(requester).create({
            'company_id': company.id, 'source_warehouse_id': source.id, 'pos_config_id': pos.id,
            'line_ids': [Command.create({
                'product_id': product.id, 'uom_id': product.uom_id.id, 'requested_qty': 5,
            })],
        })
        request.with_user(requester).action_submit()

        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([('name', '=', 'ff_stock_transfer_request')])._update_translations(['ar_001'])
        with self.assertRaisesRegex(ValidationError, 'المتاح'):
            request.with_user(manager).with_context(lang='ar_001')._ship_quantities({product: 5})
        self.assertFalse(request.sudo().picking_ids)

    def test_standard_transfer_menus_are_hidden_only_for_addon_users(self):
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
        self.assertNotIn(transfer_menu.id, Menu.with_user(transfer_user)._visible_menu_ids())
        self.assertIn(transfer_menu.id, Menu.with_user(stock_user)._visible_menu_ids())

    def test_tracked_receipt_selects_exact_shipped_lot(self):
        company = self.env.company
        source = self.env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
        company.ff_transfer_request_main_warehouse_id = source
        destination = self.env['stock.warehouse'].create({
            'name': 'Tracked Transfer Destination', 'code': 'TTD', 'company_id': company.id,
        })
        destination._create_missing_pos_picking_types()
        pos = self._create_pos(destination, 'Tracked Transfer POS')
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
            'company_id': company.id, 'pos_config_id': pos.id,
            'line_ids': [Command.create({
                'product_id': product.id, 'uom_id': product.uom_id.id, 'requested_qty': 2,
            })],
        })
        request.action_submit()
        shipment = request._ship_quantities({product: 2})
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
        destination._create_missing_pos_picking_types()
        pos = self._create_pos(destination, 'Settlement POS')
        product = self.env['product.product'].create({'name': 'Settlement Product', 'is_storable': True})
        self.env['stock.quant']._update_available_quantity(product, source.lot_stock_id, 5)
        request = self.env['ff.stock.transfer.request'].sudo().create({
            'company_id': company.id, 'pos_config_id': pos.id,
            'line_ids': [Command.create({
                'product_id': product.id, 'uom_id': product.uom_id.id, 'requested_qty': 5,
            })],
        })
        request.action_submit()
        request._ship_quantities({product: 5})
        request._receive_quantities({product: 2}, 'Three units not received.')
        self.assertEqual(request.pending_receipt_qty, 3)
        with self.assertRaises(ValidationError):
            request._settle_discrepancy({product: 1}, {}, 'return', '')
        request._settle_discrepancy({product: 1}, {}, 'return', 'Returned unopened.')
        self.assertEqual(request.line_ids.settled_return_qty, 1)
        self.assertEqual(request.pending_receipt_qty, 2)
        request._settle_discrepancy({product: 2}, {}, 'loss', 'Approved shortage after investigation.')
        self.assertEqual(request.line_ids.settled_loss_qty, 2)
        self.assertEqual(request.pending_receipt_qty, 0)
        self.assertEqual(request.state, 'completed')
        self.assertTrue(request.loss_move_ids.is_scrap)
        self.assertEqual(request.loss_move_ids.state, 'done')
