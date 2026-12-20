from odoo import fields, models


class TransferWarehouseChoice(models.Model):
    _name = 'ff.transfer.warehouse.choice'
    _description = 'Transfer Source Warehouse Choice'
    _auto = False
    _rec_name = 'name'
    _order = 'name, id'

    name = fields.Char(readonly=True)
    company_id = fields.Many2one('res.company', readonly=True)
    active = fields.Boolean(readonly=True)

    def init(self):
        # Only identification fields are exposed. Warehouse operations and
        # stock quantities remain on their original, restricted models.
        self.env.cr.execute("""
            CREATE OR REPLACE VIEW ff_transfer_warehouse_choice AS
            SELECT id, name, company_id, active FROM stock_warehouse
        """)
