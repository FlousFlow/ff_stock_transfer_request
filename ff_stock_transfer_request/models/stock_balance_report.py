from io import BytesIO
from math import ceil

import xlsxwriter

from odoo import api, fields, models, tools, Command
from odoo.exceptions import AccessError, UserError
from odoo.tools.binary import BinaryBytes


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

    opening_target_qty = fields.Float('Opening Target', readonly=True, digits='Product Unit', aggregator=False)
    forecast_weight = fields.Float('Sales Forecast Weight (%)', readonly=True, digits=(16, 2), aggregator=False)
    sales_qty = fields.Float('Net Sales in History', readonly=True, digits='Product Unit', aggregator=False)
    daily_demand_qty = fields.Float('Average Daily Demand', readonly=True, digits='Product Unit', aggregator=False)
    open_request_qty = fields.Float('Unshipped Open Requests', readonly=True, digits='Product Unit', aggregator=False)
    forecast_need_qty = fields.Float('Forecast Target', readonly=True, digits='Product Unit', aggregator=False)
    suggested_qty = fields.Float('Suggested Transfer', readonly=True, digits='Product Unit', aggregator=False)

    @api.model
    def _flush_balance_sources(self):
        # SQL views have no ORM dependency graph. Make pending native stock
        # changes visible before querying the report, even in one transaction.
        self.env['stock.quant'].flush_model(['quantity', 'reserved_quantity', 'location_id', 'product_id', 'company_id'])
        self.env['stock.location'].flush_model(['usage', 'warehouse_id'])
        self.env['stock.warehouse'].flush_model(['active', 'company_id'])
        self.env['stock.move'].flush_model(['state', 'quantity', 'uom_id', 'product_id', 'picking_id', 'origin_returned_move_id', 'transfer_loss_request_id', 'date', 'company_id', 'location_id', 'location_dest_id'])
        self.env['stock.picking'].flush_model(['transfer_request_id', 'transfer_request_stage'])
        self.env['ff.stock.transfer.request'].flush_model(['state', 'company_id', 'destination_warehouse_id'])
        self.env['ff.stock.transfer.request.line'].flush_model(['request_id', 'product_id', 'uom_id', 'requested_qty'])
        self.env['product.product'].flush_model(['default_code', 'barcode', 'product_tmpl_id', 'active'])
        self.env['product.template'].flush_model(['uom_id', 'active', 'is_storable', 'tracking', 'company_id'])
        self.env['uom.uom'].flush_model(['factor'])
        self.env['res.company'].flush_model(['ff_forecast_history_days', 'ff_forecast_coverage_days', 'ff_forecast_safety_days', 'ff_forecast_transition_sales_days'])
        self.env['ff.transfer.forecast.target'].flush_model(['active', 'company_id', 'category_id', 'warehouse_id', 'target_qty'])
        self.env['product.template'].flush_model(['categ_id'])
        self.env['product.category'].flush_model(['parent_path'])

    @api.model
    @api.private
    @api.readonly
    def search_fetch(self, domain, field_names=None, offset=0, limit=None, order=None):
        self._flush_balance_sources()
        self.invalidate_model(flush=False)
        return super().search_fetch(domain, field_names, offset=offset, limit=limit, order=order)

    def read(self, fields=None, load='_classic_read'):
        self._flush_balance_sources()
        self.invalidate_recordset(flush=False)
        return super().read(fields, load=load)

    def export_data(self, fields_to_export):
        self.check_access('read')
        self._flush_balance_sources()
        self.invalidate_recordset(flush=False)
        return super().export_data(fields_to_export)

    def action_export_excel(self, filtered=False):
        """Export selected rows or the complete current search under caller rules."""
        if not (self.env.user.has_group('ff_stock_transfer_request.group_transfer_request_user')
                or self.env.user.has_group('ff_stock_transfer_request.group_transfer_request_manager')):
            raise AccessError(self.env._('You cannot export stock balances.'))
        if filtered:
            domain = self.env.context.get('active_domain')
            if domain is None:
                raise UserError(self.env._('Open the stock balances list to export its filters.'))
        else:
            if not self:
                raise UserError(self.env._('Select at least one stock balance.'))
            self.check_access('read')
            domain = [('id', 'in', self.ids)]

        columns = [
            'warehouse_id', 'product_id', 'default_code', 'barcode', 'uom_id',
            'on_hand_qty', 'reserved_qty', 'available_qty', 'in_transit_qty',
            'opening_target_qty', 'forecast_weight', 'sales_qty', 'daily_demand_qty',
            'open_request_qty', 'forecast_need_qty', 'suggested_qty',
        ]
        labels = self.fields_get(columns, attributes=['string'])
        output = BytesIO()
        workbook = xlsxwriter.Workbook(output, {'constant_memory': True, 'strings_to_formulas': False})
        header = workbook.add_format({'bold': True, 'bg_color': '#714B67', 'font_color': '#FFFFFF'})
        number = workbook.add_format({'num_format': '#,##0.00####'})
        sheet = workbook.add_worksheet(self.env._('Stock Balances'))
        sheet.right_to_left()
        sheet.freeze_panes(1, 2)
        for col, field in enumerate(columns):
            sheet.write_string(0, col, labels[field]['string'], header)
        sheet.set_column(0, 1, 32)
        sheet.set_column(2, 4, 20)
        sheet.set_column(5, len(columns) - 1, 19)
        row_number = 1
        offset = 0
        while True:
            rows = self.search(domain, order='id', offset=offset, limit=1000)
            if not rows:
                break
            for values in rows.read(columns):
                if row_number >= 1048576:
                    workbook.close()
                    raise UserError(self.env._('Too many rows for one Excel sheet. Narrow the filters.'))
                for col, field in enumerate(columns):
                    value = values.get(field)
                    if isinstance(value, (tuple, list)):
                        value = value[1]
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        sheet.write_number(row_number, col, value, number)
                    elif value is not False and value is not None:
                        sheet.write_string(row_number, col, str(value))
                row_number += 1
            offset += len(rows)
        if row_number == 1:
            workbook.close()
            raise UserError(self.env._('No stock balances match the selection.'))
        sheet.autofilter(0, 0, row_number - 1, len(columns) - 1)
        workbook.close()
        export = self.env['ff.stock.balance.export'].create({
            'file_name': 'stock_balances.xlsx',
            'file_data': BinaryBytes(output.getvalue(), filename='stock_balances.xlsx'),
        })
        return {
            'type': 'ir.actions.act_url',
            'url': '/web/content?model=ff.stock.balance.export&id=%s&field=file_data&filename_field=file_name&download=true' % export.id,
            'target': 'self',
        }

    def action_create_forecast_request(self):
        return self._create_transfer_request(forecast=True)

    def action_create_transfer_request(self):
        return self._create_transfer_request(forecast=False)

    def _create_transfer_request(self, forecast=False):
        """Create a regular editable draft from the selected, accessible rows."""
        Request = self.env['ff.stock.transfer.request']
        Request._check_role('ff_stock_transfer_request.group_transfer_request_user')
        if not self:
            raise UserError(self.env._('Select at least one stock balance.'))

        # Re-read the current report under the caller's permissions. A crafted
        # active_ids, stale selection or warehouse reassignment must not expose
        # another branch's quantities or silently create a partial request.
        rows = self.search([('id', 'in', self.ids)])
        if set(rows.ids) != set(self.ids):
            raise AccessError(self.env._('Some selected stock balances are no longer available. Refresh the report and select them again.'))
        rows.check_access('read')
        if len(rows.warehouse_id) != 1 or len(rows.company_id) != 1:
            raise UserError(self.env._('Select products from one warehouse only.'))
        company, warehouse = rows.company_id, rows.warehouse_id
        if company != self.env.company:
            raise UserError(self.env._('Switch to the request company before performing this operation.'))
        main = Request._source_for_destination(company, warehouse)
        if not main:
            raise UserError(self.env._('Configure a supply source for this destination before creating requests.'))
        if not warehouse.active:
            raise UserError(self.env._('Select an active destination warehouse.'))
        if warehouse not in Request._allowed_branch_warehouses(company):
            raise AccessError(self.env._('You can only request stock for your assigned warehouse.'))

        if forecast:
            if main.id == warehouse.id:
                raise UserError(self.env._('The source and destination warehouses must differ.'))
            # Serialize forecast drafts for this destination. Updating the lock
            # row also makes concurrent repeatable-read transactions retry.
            self.env.cr.execute(
                'UPDATE stock_warehouse SET ff_forecast_lock_version = COALESCE(ff_forecast_lock_version, 0) + 1 WHERE id = %s',
                [warehouse.id])
            rows.invalidate_recordset(flush=False)
        lines = []
        seen = set()
        for row in rows:
            product = row.product_id
            product.check_access('read')
            if not product.active:
                raise UserError(self.env._('Archived products cannot be requested.'))
            if not product.is_storable:
                raise UserError(self.env._('Only storable products can be transferred.'))
            if product.id in seen:
                continue
            seen.add(product.id)
            uom = product.uom_id
            # A negative available balance suggests the shortage, otherwise
            # suggest one stock unit. Incoming quantities are shown separately
            # in the report; users may adjust this suggestion before submission.
            qty = uom.round(-row.available_qty, rounding_method='UP') if uom.compare(row.available_qty, 0) < 0 else 1.0
            if forecast:
                qty = row.suggested_qty
                if uom.compare(qty, 0) <= 0:
                    continue
            if product.tracking == 'serial':
                qty = ceil(qty)
            lines.append(Command.create({'product_id': product.id, 'uom_id': uom.id, 'requested_qty': qty}))

        if not lines:
            raise UserError(self.env._('No selected products currently need a forecast transfer.'))

        # Never elevate permissions or inherit arbitrary default_* values
        # from an RPC caller. Standard create validates the warehouse, role,
        # company and draft-only fields again.
        context = {k: v for k, v in self.env.context.items()
                   if not k.startswith(('default_', 'search_default_')) and k not in ('active_id', 'active_ids', 'active_model')}
        request = Request.with_context(context).create({
            'company_id': company.id,
            'user_id': self.env.uid,
            'destination_warehouse_id': warehouse.id,
            'line_ids': lines,
        })
        request._check_lines()
        action = request._open_transfer_form()
        action['views'] = [(self.env.ref('ff_stock_transfer_request.view_transfer_request_form').id, 'form')]
        return action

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
                ), demand AS (
                    SELECT w.company_id, w.id AS warehouse_id, m.product_id,
                           COUNT(DISTINCT (m.date::date)) FILTER (WHERE src.usage = 'internal' AND m.quantity > 0) AS sales_days,
                           GREATEST(0, SUM(m.quantity * mu.factor / NULLIF(pu.factor, 0)
                               * CASE WHEN src.usage = 'internal' THEN 1 ELSE -1 END)) AS sales_qty
                    FROM stock_move m
                    JOIN stock_location src ON src.id = m.location_id
                    JOIN stock_location dst ON dst.id = m.location_dest_id
                    JOIN stock_warehouse w ON w.id = CASE WHEN src.usage = 'internal'
                        THEN src.warehouse_id ELSE dst.warehouse_id END AND w.company_id = m.company_id
                    JOIN res_company co ON co.id = w.company_id
                    JOIN product_product pp ON pp.id = m.product_id
                    JOIN product_template pt ON pt.id = pp.product_tmpl_id
                    JOIN uom_uom mu ON mu.id = m.uom_id
                    JOIN uom_uom pu ON pu.id = pt.uom_id
                    WHERE m.state = 'done' AND w.active
                      AND ((src.usage = 'internal' AND dst.usage = 'customer')
                        OR (src.usage = 'customer' AND dst.usage = 'internal'))
                      AND m.date >= (now() AT TIME ZONE 'UTC') - COALESCE(NULLIF(co.ff_forecast_history_days, 0), 30) * interval '1 day'
                      AND m.date <= (now() AT TIME ZONE 'UTC')
                    GROUP BY w.company_id, w.id, m.product_id
                ), pending AS (
                    SELECT r.company_id, r.destination_warehouse_id AS warehouse_id, l.product_id,
                           SUM(GREATEST(0, l.requested_qty * lu.factor / NULLIF(pu.factor, 0)
                               - COALESCE(m.shipped, 0))) AS open_qty
                    FROM ff_stock_transfer_request_line l
                    JOIN ff_stock_transfer_request r ON r.id = l.request_id
                    JOIN product_product pp ON pp.id = l.product_id
                    JOIN product_template pt ON pt.id = pp.product_tmpl_id
                    JOIN uom_uom lu ON lu.id = l.uom_id
                    JOIN uom_uom pu ON pu.id = pt.uom_id
                    LEFT JOIN movement m ON m.request_id = r.id AND m.product_id = l.product_id
                    WHERE r.state IN ('draft', 'submitted', 'partially_shipped', 'awaiting_receipt',
                                      'partially_received', 'receipt_discrepancy')
                    GROUP BY r.company_id, r.destination_warehouse_id, l.product_id
                ), target_rules AS (
                    SELECT DISTINCT ON (w.id, pc.id) w.id AS warehouse_id, pc.id AS category_id,
                           r.target_qty
                    FROM ff_transfer_forecast_target r
                    JOIN stock_warehouse w ON w.company_id = r.company_id AND w.active
                        AND (r.warehouse_id IS NULL OR r.warehouse_id = w.id)
                    JOIN product_category rc ON rc.id = r.category_id
                    JOIN product_category pc ON pc.parent_path LIKE rc.parent_path || '%'
                    WHERE r.active
                    ORDER BY w.id, pc.id, length(rc.parent_path) DESC, r.warehouse_id NULLS LAST
                ), balances AS (
                    SELECT w.id AS warehouse_id, w.company_id, pp.id AS product_id,
                           pp.default_code, pp.barcode, pt.uom_id, CASE WHEN pt.tracking = 'serial' THEN 1::numeric
                               ELSE power(10::numeric, -COALESCE((SELECT digits FROM decimal_precision
                                   WHERE name = 'Product Unit' LIMIT 1), 2)) END AS rounding,
                           COALESCE(q.on_hand_qty, 0) AS on_hand_qty,
                           COALESCE(q.reserved_qty, 0) AS reserved_qty,
                           COALESCE(t.in_transit_qty, 0) AS in_transit_qty,
                           COALESCE(d.sales_qty, 0) AS sales_qty,
                           COALESCE(d.sales_qty, 0) / COALESCE(NULLIF(co.ff_forecast_history_days, 0), 30) AS daily_demand,
                           COALESCE(p.open_qty, 0) AS open_qty,
                           tr.target_qty AS opening_target,
                           CASE WHEN tr.target_qty IS NULL THEN 1::numeric
                                WHEN COALESCE(d.sales_qty, 0) <= 0 THEN 0::numeric
                                ELSE LEAST(1::numeric, COALESCE(d.sales_days, 0)::numeric
                                    / COALESCE(NULLIF(co.ff_forecast_transition_sales_days, 0), 14)) END AS forecast_weight,
                           COALESCE(NULLIF(co.ff_forecast_coverage_days, 0), 14)
                               + COALESCE(co.ff_forecast_safety_days, 4) AS target_days
                    FROM stock_warehouse w
                    JOIN res_company co ON co.id = w.company_id
                    CROSS JOIN product_product pp
                    JOIN product_template pt ON pt.id = pp.product_tmpl_id
                    JOIN uom_uom pu ON pu.id = pt.uom_id
                    LEFT JOIN warehouse_quants q ON q.company_id = w.company_id AND q.warehouse_id = w.id AND q.product_id = pp.id
                    LEFT JOIN transit t ON t.company_id = w.company_id AND t.warehouse_id = w.id AND t.product_id = pp.id
                    LEFT JOIN target_rules tr ON tr.warehouse_id = w.id AND tr.category_id = pt.categ_id
                    LEFT JOIN demand d ON d.company_id = w.company_id AND d.warehouse_id = w.id AND d.product_id = pp.id
                    LEFT JOIN pending p ON p.company_id = w.company_id AND p.warehouse_id = w.id AND p.product_id = pp.id
                    WHERE w.active AND pp.active AND pt.active AND pt.is_storable
                      AND (pt.company_id IS NULL OR pt.company_id = w.company_id)
                ), forecast AS (
                    SELECT b.*, COALESCE(b.opening_target, 0) * (1 - b.forecast_weight)
                           + b.daily_demand * b.target_days * b.forecast_weight AS forecast_target
                    FROM balances b
                )
                SELECT b.warehouse_id::bigint * 2147483648 + b.product_id AS id,
                       b.company_id, b.warehouse_id, b.product_id, b.default_code, b.barcode, b.uom_id,
                       b.on_hand_qty, b.reserved_qty, b.on_hand_qty - b.reserved_qty AS available_qty,
                       b.in_transit_qty, b.sales_qty, b.daily_demand AS daily_demand_qty,
                       b.open_qty AS open_request_qty, b.forecast_target AS forecast_need_qty,
                       b.opening_target AS opening_target_qty, b.forecast_weight * 100 AS forecast_weight,
                       CASE WHEN b.rounding > 0 THEN
                           CEIL(GREATEST(0, b.forecast_target
                               - (b.on_hand_qty - b.reserved_qty) - b.in_transit_qty - b.open_qty
                           )::numeric / b.rounding::numeric - 0.000000001) * b.rounding
                       ELSE 0 END AS suggested_qty
                FROM forecast b
            )
        """)



class StockQuant(models.Model):
    _inherit = 'stock.quant'

    @api.model
    def _update_available_quantity(self, *args, **kwargs):
        result = super()._update_available_quantity(*args, **kwargs)
        self.env['ff.stock.balance.report'].invalidate_model(flush=False)
        return result


class StockBalanceExport(models.TransientModel):
    _name = 'ff.stock.balance.export'
    _description = 'Stock Balance Excel Export'

    file_name = fields.Char(required=True, readonly=True)
    file_data = fields.Binary(required=True, readonly=True, attachment=False)
