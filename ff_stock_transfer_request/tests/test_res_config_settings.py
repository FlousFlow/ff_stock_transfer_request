from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestStockTransferRequestSettings(TransactionCase):
    def test_zero_and_stale_config_ids_are_empty_many2ones(self):
        params = self.env["ir.config_parameter"].sudo()
        params.set_int("ff_stock_transfer_request.main_warehouse_id", 0)
        params.set_int("ff_stock_transfer_request.transit_location_id", 0)

        values = self.env["res.config.settings"].default_get([
            "ff_main_warehouse_id",
            "ff_transit_location_id",
        ])
        self.assertFalse(values["ff_main_warehouse_id"])
        self.assertFalse(values["ff_transit_location_id"])

        params.set_int("ff_stock_transfer_request.main_warehouse_id", 999999999)
        params.set_int("ff_stock_transfer_request.transit_location_id", 999999999)
        values = self.env["res.config.settings"].default_get([
            "ff_main_warehouse_id",
            "ff_transit_location_id",
        ])
        self.assertFalse(values["ff_main_warehouse_id"])
        self.assertFalse(values["ff_transit_location_id"])
