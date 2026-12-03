# Odoo 20 Engineering Log

## 2026-12-03 — `ff_stock_transfer_request` 20.0.1.0.9

- **Scope:** Reworked the addon around branch POS requests, explicit source-warehouse officers, POS requesters/receivers, final partial shipment decisions, decline reasons, actual receipt confirmation, and scoped hiding of native transfer menus.
- **Evidence:** Reviewed the existing addon, Odoo 20 source/runtime, previous module versions, current security rules, and the reported RPC/access failures. The addon stays on native `stock.picking` and `stock.move` operations.
- **Decisions:** Map staff explicitly on POS/warehouse records so no default user warehouse is required. Store main source and transit settings on `res.company` to avoid cross-company global parameters. Block request creation until that company's main source is configured. Protect workflow and warehouse fields in server-side writes. Preserve historical requests and copy prior global settings through migration.
- **Tests:** Odoo 20 upgrade and focused module suite on local `ff_dev_local20_20261119`: 6 test methods / 10 assertions cases, 0 failures, 0 errors. Covers partial shipment and actual receipt with discrepancy reason, activities, decline reason, POS assignment, company-specific settings, and native Transfers menu visibility. Arabic PO compiled with `msgfmt --check --check-format`.
- **Boundaries:** No remote database was upgraded and no Git commit/push has been made yet. Real production data, tracked-product lot/serial flow, and browser UI interaction still require verification before closing the goal.
