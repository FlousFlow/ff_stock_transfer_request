from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import Form, TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestTransferDraftForm(TransactionCase):
    def test_requester_can_save_form_draft_only(self):
        company = self.env.company
        main = self.env["stock.warehouse"].search([("company_id", "=", company.id)], limit=1)
        company.ff_transfer_request_main_warehouse_id = main
        branch = self.env["stock.warehouse"].create({
            "name": "Draft Form Branch", "code": "DFB", "company_id": company.id,
        })
        user = self.env["res.users"].create({
            "name": "Draft Form Requester", "login": "draft-form-requester",
            "company_id": company.id, "company_ids": [Command.set([company.id])],
            "group_ids": [Command.set([
                self.env.ref("base.group_user").id,
                self.env.ref("ff_stock_transfer_request.group_transfer_request_user").id,
            ])],
        })
        user.with_company(company).property_warehouse_id = branch
        product = self.env["product.product"].create({"name": "Draft Form Product", "is_storable": True})
        Request = self.env["ff.stock.transfer.request"].with_user(user)
        form = Form(Request, view="ff_stock_transfer_request.view_transfer_request_form")
        with form.line_ids.new() as line:
            line.product_id = product
            line.requested_qty = 15
        request = form.save()
        self.assertEqual(request.state, "draft")
        self.assertEqual(request.line_ids.requested_qty, 15)
        self.assertEqual(request.destination_warehouse_id.id, branch.id)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            Request.create({"state": "submitted"})
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            Request.create({"state": "draft", "submitted_by": user.id})
