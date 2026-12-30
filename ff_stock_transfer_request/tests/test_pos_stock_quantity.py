from odoo.tests.common import TransactionCase


class TestPosStockQuantity(TransactionCase):
    def test_pos_loader_includes_current_quantities(self):
        fields = self.env["product.template"]._load_pos_data_fields(False)
        self.assertIn("qty_available", fields)
        self.assertIn("free_qty", fields)

    def test_stock_quantity_endpoint_is_safe_for_missing_config(self):
        self.assertEqual(
            self.env["product.template"].get_pos_stock_quantities([], 0),
            {},
        )
