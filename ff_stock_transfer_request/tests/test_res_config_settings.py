from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestStockTransferRequestSettings(TransactionCase):
    def test_settings_are_company_scoped(self):
        company = self.env.company
        other_company = self.env['res.company'].create({'name': 'Transfer Request Other Company'})
        warehouse = self.env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
        company.ff_transfer_request_main_warehouse_id = warehouse
        settings = self.env['res.config.settings'].create({'company_id': company.id})
        self.assertEqual(settings.ff_main_warehouse_id, warehouse)
        other_settings = self.env['res.config.settings'].create({'company_id': other_company.id})
        self.assertFalse(other_settings.ff_main_warehouse_id)

    def test_loss_account_is_company_scoped(self):
        company = self.env.company
        other = self.env['res.company'].create({'name': 'Other Transfer Loss Company'})
        Account = self.env['account.account']
        account = Account.with_company(company).create({'name': 'Transfer Loss', 'code': 'FFL001', 'account_type': 'expense'})
        wrong_type = Account.with_company(company).create({'name': 'Transfer Asset', 'code': 'FFA001', 'account_type': 'asset_current'})
        company.ff_transfer_loss_account_id = account
        settings = self.env['res.config.settings'].create({'company_id': company.id})
        self.assertEqual(settings.ff_loss_account_id, account)
        self.assertFalse(other.ff_transfer_loss_account_id)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            company.ff_transfer_loss_account_id = wrong_type
        location = company._ff_get_loss_location()
        self.assertEqual(location.valuation_account_id, account)
        self.assertEqual(location.company_id, company)
        self.assertEqual(company._ff_get_loss_location(), location)
