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
