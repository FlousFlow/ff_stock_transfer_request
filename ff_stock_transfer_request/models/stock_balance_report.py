from odoo import fields, models, tools


class StockBalanceReport(models.Model):
    _name = 'ff.stock.balance.report'
    _description = 'Stock Balances'
    _auto = False
    _rec_name = 'product_id'
    _order = 'warehouse_id, product_id, id'

    company_id = fields.Many2one('res.company', string='Company', readonly=True)
    warehouse_id = fields.Many2one('stock.warehouse', string='Warehouse', readonly=True)
    product_id = fields.Many2one('product.product', string='Product', readonly=True)
    default_code = fields.Char('Internal Reference', readonly=True)
    barcode = fields.Char('Barcode', readonly=True)
    uom_id = fields.Many2one('uom.uom', string='Stock UoM', readonly=True)
    on_hand_qty = fields.Float('On Hand Quantity', readonly=True, digits='Product Unit', aggregator=False)
    reserved_qty = fields.Float('Reserved Quantity', readonly=True, digits='Product Unit', aggregator=False)
    available_qty = fields.Float('Available Quantity', readonly=True, digits='Product Unit', aggregator=False)
    in_transit_qty = fields.Float('In Transit Quantity', readonly=True, digits='Product Unit', aggregator=False,
                                  help='Net quantity shipped to this warehouse through transfer requests, not yet received, returned or settled as loss.')

    def init(self):
        tools.drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute("""
            CREATE VIEW ff_stock_balance_report AS (
                WITH RECURSIVE move_chain AS (
                    SELECT m.id AS move_id, m.id AS ancestor_id, m.origin_returned_move_id AS parent_id,
                           p.transfer_request_id AS request_id, 1 AS sign, ARRAY[m.id] AS visited
                    FROM stock_move m JOIN stock_picking p ON p.id = m.picking_id
                    WHERE m.state = 'done' AND p.transfer_request_id IS NOT NULL
                    UNION ALL
                    SELECT c.move_id, parent.id, parent.origin_returned_move_id,
                           c.request_id, -c.sign, c.visited || parent.id
                    FROM move_chain c JOIN stock_move parent ON parent.id = c.parent_id
                    WHERE NOT parent.id = ANY(c.visited)
                ), classified AS (
                    SELECT c.request_id, m.product_id, m.quantity * mu.factor / NULLIF(pu.factor, 0) * c.sign AS qty,
                           p.transfer_request_stage AS stage, m.date AS movement_date
                    FROM move_chain c
                    JOIN stock_move m ON m.id = c.move_id
                    JOIN stock_move root ON root.id = c.ancestor_id
                    JOIN stock_picking p ON p.id = root.picking_id AND p.transfer_request_id = c.request_id
                    JOIN product_product pp ON pp.id = m.product_id
                    JOIN product_template pt ON pt.id = pp.product_tmpl_id
                    JOIN uom_uom mu ON mu.id = m.uom_id
                    JOIN uom_uom pu ON pu.id = pt.uom_id
                    WHERE c.parent_id IS NULL AND p.transfer_request_stage IN ('ship','receive','settle_return')
                    UNION ALL
                    SELECT m.transfer_loss_request_id, m.product_id, m.quantity * mu.factor / NULLIF(pu.factor, 0),
                           'loss', m.date
                    FROM stock_move m
                    JOIN product_product pp ON pp.id = m.product_id
                    JOIN product_template pt ON pt.id = pp.product_tmpl_id
                    JOIN uom_uom mu ON mu.id = m.uom_id
                    JOIN uom_uom pu ON pu.id = pt.uom_id
                    WHERE m.state = 'done' AND m.transfer_loss_request_id IS NOT NULL
                ), movement AS (
                    SELECT request_id, product_id,
                           COALESCE(SUM(qty) FILTER (WHERE stage = 'ship'), 0) AS shipped,
                           COALESCE(SUM(qty) FILTER (WHERE stage = 'receive'), 0) AS received,
                           COALESCE(SUM(qty) FILTER (WHERE stage = 'settle_return'), 0) AS returned,
                           COALESCE(SUM(qty) FILTER (WHERE stage = 'loss'), 0) AS lost,
                           MAX(movement_date) FILTER (WHERE stage IN ('receive','settle_return','loss')) AS last_receipt_event
                    FROM classified GROUP BY request_id, product_id
                )
                , warehouse_quants AS (
                    SELECT w.company_id, w.id AS warehouse_id, q.product_id,
                           MIN(q.id)::bigint * 2 AS row_id,
                           SUM(q.quantity) AS on_hand_qty,
                           SUM(q.reserved_quantity) AS reserved_qty
                    FROM stock_quant q
                    JOIN stock_location loc ON loc.id = q.location_id
                    JOIN stock_warehouse w ON w.id = loc.warehouse_id
                    WHERE loc.usage = 'internal' AND q.company_id = w.company_id
                      AND w.active
                    GROUP BY w.company_id, w.id, q.product_id
                ), transit AS (
                    SELECT r.company_id, r.destination_warehouse_id AS warehouse_id, m.product_id,
                           MIN(l.id)::bigint * 2 + 1 AS row_id,
                           SUM(GREATEST(0, m.shipped - m.received - m.returned - m.lost)) AS in_transit_qty
                    FROM movement m
                    JOIN ff_stock_transfer_request r ON r.id = m.request_id
                    JOIN ff_stock_transfer_request_line l ON l.request_id = r.id AND l.product_id = m.product_id
                    JOIN stock_warehouse w ON w.id = r.destination_warehouse_id AND w.company_id = r.company_id
                    WHERE w.active
                      AND r.state IN ('awaiting_receipt', 'partially_received', 'receipt_discrepancy', 'partially_shipped')
                      AND m.shipped - m.received - m.returned - m.lost > 0.000001
                    GROUP BY r.company_id, r.destination_warehouse_id, m.product_id
                ), balances AS (
                    SELECT COALESCE(q.row_id, t.row_id) AS id,
                           COALESCE(q.company_id, t.company_id) AS company_id,
                           COALESCE(q.warehouse_id, t.warehouse_id) AS warehouse_id,
                           COALESCE(q.product_id, t.product_id) AS product_id,
                           COALESCE(q.on_hand_qty, 0) AS on_hand_qty,
                           COALESCE(q.reserved_qty, 0) AS reserved_qty,
                           COALESCE(t.in_transit_qty, 0) AS in_transit_qty
                    FROM warehouse_quants q FULL OUTER JOIN transit t
                      ON q.company_id = t.company_id AND q.warehouse_id = t.warehouse_id AND q.product_id = t.product_id
                )
                SELECT b.id, b.company_id, b.warehouse_id, b.product_id,
                       pp.default_code, pp.barcode, pt.uom_id,
                       b.on_hand_qty, b.reserved_qty,
                       b.on_hand_qty - b.reserved_qty AS available_qty, b.in_transit_qty
                FROM balances b
                JOIN product_product pp ON pp.id = b.product_id
                JOIN product_template pt ON pt.id = pp.product_tmpl_id
            )
        """)
