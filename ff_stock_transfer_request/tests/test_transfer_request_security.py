from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestStockTransferRequestSecurity(TransactionCase):
    def test_request_user_can_submit_draft_request_and_post_chatter(self):
        company = self.env.company
        source = self.env["stock.warehouse"].search(
            [("company_id", "=", company.id)], limit=1
        )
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
            "property_warehouse_id": destination.id,
        })
        product = self.env["product.product"].create({
            "name": "Transfer Request Test Product",
            "is_storable": True,
        })
        request = self.env["ff.stock.transfer.request"].create({
            "company_id": company.id,
            "user_id": user.id,
            "source_warehouse_id": source.id,
            "destination_warehouse_id": destination.id,
            "line_ids": [Command.create({
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "requested_qty": 1,
            })],
        })

        try:
            request.with_user(user).action_submit()
        except AccessError as error:
            self.fail(f"Submitting a draft request should allow its chatter post: {error}")

        self.assertEqual(request.state, "submitted")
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
