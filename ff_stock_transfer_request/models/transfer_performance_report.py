from odoo import fields, models, tools, _


class TransferPerformanceReport(models.Model):
    _name = 'ff.stock.transfer.performance.report'
    _description = 'Transfer Performance Analysis'
    _auto = False
    _rec_name = 'request_id'
    _order = 'request_date desc, id desc'

    request_id = fields.Many2one('ff.stock.transfer.request', readonly=True)
    company_id = fields.Many2one('res.company', readonly=True)
    source_warehouse_id = fields.Many2one('stock.warehouse', string='Source Warehouse', readonly=True)
    destination_warehouse_id = fields.Many2one('stock.warehouse', string='Destination Warehouse', readonly=True)
    user_id = fields.Many2one('res.users', string='Requesting User', readonly=True)
    shipped_by = fields.Many2one('res.users', string='Shipped By', readonly=True)
    received_by = fields.Many2one('res.users', string='Received By', readonly=True)
    request_date = fields.Datetime(readonly=True)
    requested_delivery_date = fields.Date(readonly=True)
    submitted_at = fields.Datetime(readonly=True)
    shipped_at = fields.Datetime(readonly=True)
    received_at = fields.Datetime(readonly=True)
    state = fields.Selection(selection=lambda self: self.env['ff.stock.transfer.request']._fields['state'].selection,
                             string='Status', readonly=True)
    request_count = fields.Integer("Requests", readonly=True, aggregator='sum')
    open_count = fields.Integer("Open Requests", readonly=True, aggregator='sum')
    overdue_count = fields.Integer("Overdue Requests", readonly=True, aggregator='sum')
    in_transit_count = fields.Integer("Requests with Stock in Transit", readonly=True, aggregator='sum')
    discrepancy_count = fields.Integer("Open Receipt Discrepancies", readonly=True, aggregator='sum')
    short_shipment_count = fields.Integer("Short Shipment Requests", readonly=True, aggregator='sum')
    completed_count = fields.Integer("Completed Requests", readonly=True, aggregator='sum')
    product_line_count = fields.Integer("Product Lines", readonly=True, aggregator='sum')
    fulfilled_line_count = fields.Integer("Fully Shipped Product Lines", readonly=True, aggregator='sum')
    fulfillment_rate = fields.Float("Average Shipment Fulfillment (%)", readonly=True, aggregator='avg', digits=(16, 2), help="Mean of per-product shipment percentages, capped at 100%, averaged equally over shipped requests.")
    receipt_rate = fields.Float("Average Net Receipt (%)", readonly=True, aggregator='avg', digits=(16, 2), help="Mean of per-product net received/shipped percentages after receipt confirmation.")
    preparation_days = fields.Float("Average Preparation Days", readonly=True, aggregator='avg', digits=(16, 2), help="Elapsed days from submission to shipment.")
    completion_days = fields.Float("Average Completion Days", readonly=True, aggregator='avg', digits=(16, 2), help="Elapsed days from submission to final receipt or settlement for completed requests.")

    def action_open_request(self):
        self.ensure_one()
        self.check_access('read')
        return self.request_id._open_transfer_form()

    def init(self):
        tools.drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute("""
            CREATE VIEW ff_stock_transfer_performance_report AS (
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
                ), lines AS (
                    SELECT l.request_id, l.requested_qty * lu.factor / NULLIF(pu.factor, 0) AS requested,
                           COALESCE(m.shipped, 0) AS shipped, COALESCE(m.received, 0) AS received,
                           COALESCE(m.returned, 0) AS returned, COALESCE(m.lost, 0) AS lost, m.last_receipt_event
                    FROM ff_stock_transfer_request_line l
                    JOIN product_product pp ON pp.id = l.product_id
                    JOIN product_template pt ON pt.id = pp.product_tmpl_id
                    JOIN uom_uom lu ON lu.id = l.uom_id JOIN uom_uom pu ON pu.id = pt.uom_id
                    LEFT JOIN movement m ON m.request_id = l.request_id AND m.product_id = l.product_id
                ), metrics AS (
                    SELECT request_id, COUNT(*) AS product_line_count,
                           COUNT(*) FILTER (WHERE requested > 0 AND shipped >= requested) AS fulfilled_line_count,
                           BOOL_OR(shipped < requested) AS short_shipment,
                           BOOL_OR(shipped - received - returned - lost > 0.000001) AS in_transit,
                           AVG(100.0 * LEAST(1.0, GREATEST(0.0, shipped / NULLIF(requested, 0)))) FILTER (WHERE requested > 0) AS fulfillment,
                           AVG(100.0 * LEAST(1.0, GREATEST(0.0, received / NULLIF(shipped, 0)))) FILTER (WHERE shipped > 0) AS receipt_rate,
                           MAX(last_receipt_event) AS last_receipt_event
                    FROM lines GROUP BY request_id
                )
                SELECT r.id, r.id AS request_id, r.company_id, r.source_warehouse_id,
                       r.destination_warehouse_id, r.user_id, r.shipped_by, r.received_by,
                       r.request_date, r.requested_delivery_date, r.submitted_at, r.shipped_at, r.received_at,
                       r.state, 1 AS request_count,
                       CASE WHEN r.state NOT IN ('draft','completed','declined','cancelled') THEN 1 ELSE 0 END AS open_count,
                       CASE WHEN r.state NOT IN ('draft','completed','declined','cancelled')
                                  AND r.requested_delivery_date < CURRENT_DATE THEN 1 ELSE 0 END AS overdue_count,
                       CASE WHEN m.in_transit THEN 1 ELSE 0 END AS in_transit_count,
                       CASE WHEN r.state = 'receipt_discrepancy' THEN 1 ELSE 0 END AS discrepancy_count,
                       CASE WHEN r.shipped_at IS NOT NULL AND m.short_shipment THEN 1 ELSE 0 END AS short_shipment_count,
                       CASE WHEN r.state = 'completed' THEN 1 ELSE 0 END AS completed_count,
                       COALESCE(m.fulfilled_line_count, 0) AS fulfilled_line_count,
                       COALESCE(m.product_line_count, 0) AS product_line_count,
                       CASE WHEN r.shipped_at IS NOT NULL AND r.state NOT IN ('draft','submitted','declined','cancelled')
                            THEN m.fulfillment END AS fulfillment_rate,
                       CASE WHEN r.receipt_confirmed THEN m.receipt_rate END AS receipt_rate,
                       CASE WHEN r.submitted_at IS NOT NULL AND r.shipped_at >= r.submitted_at
                            THEN EXTRACT(EPOCH FROM (r.shipped_at-r.submitted_at))/86400.0 END AS preparation_days,
                       CASE WHEN r.state = 'completed' AND r.submitted_at IS NOT NULL
                                  AND GREATEST(r.received_at,m.last_receipt_event) >= r.submitted_at
                            THEN EXTRACT(EPOCH FROM (GREATEST(r.received_at,m.last_receipt_event)-r.submitted_at))/86400.0 END AS completion_days
                FROM ff_stock_transfer_request r LEFT JOIN metrics m ON m.request_id = r.id
            )
        """)
