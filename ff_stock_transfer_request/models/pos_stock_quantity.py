from odoo import api, models


class ProductTemplate(models.Model):
    _inherit = "product.template"

    @api.model
    def _load_pos_data_fields(self, config):
        fields = super()._load_pos_data_fields(config)
        for field_name in ("qty_available", "free_qty"):
            if field_name not in fields:
                fields.append(field_name)
        return fields

    @api.model
    def _load_pos_data_read(self, records, config):
        values = super()._load_pos_data_read(records, config)
        # Odoo passes a pos.config recordset to _load_pos_data_read in some
        # versions, while older flows may pass its integer id. Never feed the
        # recordset itself to browse()/SQL; normalize both forms explicitly.
        if getattr(config, "_name", None) == "pos.config":
            pos_config = config.exists()
        else:
            pos_config = self.env["pos.config"].browse(config).exists()
        warehouse = pos_config.picking_type_id.warehouse_id
        if not warehouse or not values:
            return values
        quantities = {
            product.id: {
                "qty_available": product.qty_available,
                "free_qty": product.free_qty,
            }
            for product in records.with_context(warehouse_id=warehouse.id)
        }
        for value in values:
            if quantity := quantities.get(value["id"]):
                value.update(quantity)
        return values

    @api.model
    def get_pos_stock_quantities(self, product_tmpl_ids, config_id):
        if getattr(config_id, "_name", None) == "pos.config":
            config = config_id.exists()
        else:
            config = self.env["pos.config"].browse(config_id).exists()
        if not config:
            return {}
        products = self.browse(product_tmpl_ids).exists().filtered(
            lambda product: not product.company_id or product.company_id == config.company_id
        )
        warehouse = config.picking_type_id.warehouse_id
        if warehouse:
            products = products.with_context(warehouse_id=warehouse.id)
        return {
            product.id: {
                "qty_available": product.qty_available,
                "free_qty": product.free_qty,
            }
            for product in products
        }
