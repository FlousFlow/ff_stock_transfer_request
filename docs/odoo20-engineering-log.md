# Odoo 20 Engineering Log

## 2026-12-29 — live POS stock visibility

- Added current warehouse `qty_available` and `free_qty` to the POS product payload.
- Product cards and order lines now show the available quantity under the product name.
- The POS keeps an in-session quantity projection after paid offline orders and refreshes affected products from the server after successful synchronization; stock refresh failures cannot block order sync.
- Added a batch server endpoint and loader regression tests. Physical cashier and barcode flows remain to be validated after deployment.

## 2026-12-24 — 20.0.1.0.63 manager destination choice

- Clarified the destination field help in English and Arabic. Transfer Request Managers can select any active warehouse in the request company; regular requesters remain restricted to assigned warehouses.
- Added a regression assertion that a manager's destination domain includes another active same-company warehouse and that changing the draft destination still validates the configured source route.
- Upgraded `aghsan_test` from 20.0.1.0.62 and `aghsan` from 20.0.1.0.58 to 20.0.1.0.63. Both services are active and both HTTP health endpoints returned 200.
- On `aghsan_test`, the focused post-install run completed 3 tests with no reported failures. The live upgrade was run without the test suite. No inventory movements were created by the change.
- Pre-upgrade database and filestore backups were validated at `/opt/odoo/backups/stock-transfer-test-pre-20.0.1.0.63-20261224T065453Z` and `/opt/odoo/backups/stock-transfer-live-pre-20.0.1.0.63-20261224T065841Z`.

## 2026-12-03 — `ff_stock_transfer_request` 20.0.1.0.12

- **Scope:** Ensure the new insufficient-stock validation is translated in Arabic.
- **Finding:** Odoo 20 only loads Python code terms marked with `odoo-python` in the PO comments; the newly added entry lacked that marker.
- **Change:** Marked the term as an Odoo Python translation and bumped the addon version so both databases can load the corrected translation catalog.
- **Tests:** The PO reader and code translation cache resolve the Arabic term; the insufficient-stock regression asserts the Arabic validation text. Focused Odoo 20 suite: 8 post-test methods / 12 total cases, 0 failures, 0 errors. `msgfmt --check --check-format` and `git diff --check` pass. Both upgrades are pending.

## 2026-12-03 — `ff_stock_transfer_request` 20.0.1.0.11

- **Scope:** Diagnosed the generic validation dialog shown while shipping request `STR/2026/00003`.
- **Finding:** Product `0030034` is not lot/serial tracked and had one unit available in the source warehouse while the request and entered shipment quantity were 50. Odoo returned its standard backorder action; the addon incorrectly converted that action into a generic error.
- **Change:** Added a source-warehouse availability check before creating an outgoing picking, with an actionable translated message reporting available and entered quantities. This keeps the request intact and lets the warehouse officer retry with a quantity that can actually be reserved.
- **Tests:** Added a regression test asserting insufficient stock is rejected before any picking is created. Focused Odoo 20 suite: 8 post-test methods / 12 total cases, 0 failures, 0 errors. Python compilation, `msgfmt --check --check-format`, and `git diff --check` pass. Deployment is pending.

## 2026-12-03 — `ff_stock_transfer_request` 20.0.1.0.10

- **Scope:** Fixed a role mismatch that left warehouse managers unable to take action on submitted requests: manager-only access was enforced in Python, but shipment/decline/receipt buttons and transient wizard ACLs were limited to operational roles.
- **Change:** Exposed the existing shipment, decline, and receipt actions to the manager role, and granted the matching manager ACLs on their transient wizards and wizard lines. Warehouse officers and POS receivers retain their existing access.
- **Tests:** Added a regression test proving a manager can open shipment and decline actions and create all workflow wizard types. Focused Odoo test run and both database upgrades are pending.

## 2026-12-03 — `ff_stock_transfer_request` 20.0.1.0.9

- **Scope:** Reworked the addon around branch POS requests, explicit source-warehouse officers, POS requesters/receivers, final partial shipment decisions, decline reasons, actual receipt confirmation, and scoped hiding of native transfer menus.
- **Evidence:** Reviewed the existing addon, Odoo 20 source/runtime, previous module versions, current security rules, and the reported RPC/access failures. The addon stays on native `stock.picking` and `stock.move` operations.
- **Decisions:** Map staff explicitly on POS/warehouse records so no default user warehouse is required. Store main source and transit settings on `res.company` to avoid cross-company global parameters. Block request creation until that company's main source is configured. Protect workflow and warehouse fields in server-side writes. Preserve historical requests and copy prior global settings through migration.
- **Tests:** Odoo 20 upgrade and focused module suite on local `ff_dev_local20_20261119`: 6 test methods / 10 assertions cases, 0 failures, 0 errors. Covers partial shipment and actual receipt with discrepancy reason, activities, decline reason, POS assignment, company-specific settings, and native Transfers menu visibility. Arabic PO compiled with `msgfmt --check --check-format`.
- **Release:** Commit `da81505e84b4fad495aae7aa6d29d1aed1704b57` was pushed to `FlousFlow/ff_stock_transfer_request` branch `20.0`. Both `aghsan_test` and `aghsan` upgraded to `20.0.1.0.9`; the configured main warehouse was migrated/set to the uniquely named `المستودع الرئيسي` (warehouse 1). The system admin account was given the addon manager role so it can map staff.
- **Backups and health:** Before each upgrade, a PostgreSQL custom dump and matching filestore archive were created and validated under `/var/backups/odoo/ff_stock_transfer_request_*_pre_20.0.1.0.9_*`. Both Odoo services are active after restart and both login endpoints returned HTTP 200.
- **Boundaries:** Branch requester, receiver, and source-officer assignments were not guessed from POS session history because shared users occur across multiple branches. The administrator must map users explicitly on the POS configurations and source warehouse. Live tracked-lot/serial processing and an authenticated browser workflow were not exercised.

## 2026-12-21 — 20.0.1.0.49

Added a company-scoped warehouse identification projection for source selection.
The request form, list and search use the projection while stock warehouse
access remains unchanged. Existing request IDs and workflow checks are retained.
Validated the upgrade and two focused tests on an isolated copy of the live
database. No stock moves were posted by the tests.

## 2026-12-21 — 20.0.1.0.50

Fixed the submitted-request staffing warning when the source warehouse is
hidden. The internal staffing lookup uses only the warehouse ID and active
flag. Added a submitted-form read regression test; three focused tests passed
on an isolated database copy. Warehouse read restrictions remain in force.

## 2026-12-21 — ff_stock_transfer_request 20.0.1.0.51

- Added warehouse/product balance rows for active storable products without quants.
- Added configurable historical demand, coverage and safety days, with open and in-transit supply deducted.
- Added manual forecast drafts and opt-in daily warehouse scheduling under the assigned requester.
- Validation and release status are recorded with the deployment evidence.
- **Verification:** Isolated copy of aghsan_test passed the forecast, duplicate prevention, scheduled draft creation and warehouse-scoped balance tests. Clean Odoo 20 installation and post-tests completed without reported failures; the warehouse visibility integration tests were skipped on the clean installation because that integration was absent. A full run on the populated copy initially exposed fixture assumptions about additional warehouses and manager activities.
- **Release:** Code commit 7e7da8d on 20.0. Upgraded aghsan_test only to 20.0.1.0.51. Test service and login returned healthy; live service was left unchanged. Backup: /var/backups/odoo/ff_forecast_aghsan_test_20261221_032102.
- **Activation:** Scheduled action is active, with all warehouse forecast switches off by default. Configure a requester and enable each desired branch before automatic draft creation.

## 2026-12-21 — ff_stock_transfer_request 20.0.1.0.52

- Added company-scoped category opening targets, optional warehouse overrides and standard list import.
- Forecast weighting increases with distinct selling days in the configured history window. No net sales retain the opening target.
- Validated category precedence, blending, duplicate draft prevention and manager-only configuration on an isolated copy of aghsan_test.

## 2026-12-23 — 20.0.1.0.55 warehouse assignments

- Added company-dependent request warehouses on users, with the standard sales warehouse retained as a fallback.
- Added destination supply routes with allowed sources and an optional default. Without a route, only the company main source is allowed.
- Any authorized user assigned to the source can prepare or ship; destination users can receive. Preparation changes remain serialized by the request lock and the latest preparer is recorded.
- Existing requests and stock moves are unchanged. Drafts with an unconfigured source must be corrected before submission.
- Verified on a disposable Odoo 20 database. No customer databases were upgraded.

## 2026-12-23 — 20.0.1.0.56 Arabic configuration help

- Added Arabic translation for Configuration and field help for request warehouses and supply routes.
- Added descriptive help to route fields and clarified the user warehouse fallback. No assignment or stock data changed.
- Odoo 20 local upgrade passed 26 post-tests. Verified Arabic menu and field help through the ORM.
- Upgraded aghsan_test only, with database and filestore backup at /var/backups/odoo/stock-transfer-test-56-20261223T113212Z. Test health returned HTTP 200. Live remained running and unchanged.

## 2026-12-23 — 20.0.1.0.56 live deployment

- Published code commit 0a00f84 to 20.0. Live aghsan was upgraded from 20.0.1.0.54.
- The first deployment rolled back after a redundant health probe timed out. Corrected the probe and successfully repeated the upgrade.
- Verified installed version, Arabic menu and field help through the live ORM. Live service and HTTP health passed. No open transfer requests existed at preflight.
- Successful pre-upgrade backup: /var/backups/odoo/stock-transfer-live-56-20261223T114303Z.

## 2026-12-24 — 20.0.1.0.58 source-side discrepancy settlement

- Allowed assigned users of either warehouse to open and complete return-to-source settlement for receipt discrepancies. Inventory-loss approval remains manager-only and enforced server-side.
- Added an actionable discrepancy activity for the source shipper; synchronized existing test request `STR/2026/00022` so `test2` receives the task as well.
- Verified Python compilation, XML parsing, translation catalog checks, and the focused discrepancy settlement/security test on `aghsan_test`. Browser verification showed the source user action and return-to-source wizard.
- Published commit `014a59200f0415a0e8bf3801ba3ebaab7304d90a` to GitHub branch `20.0` and upgraded live database `aghsan` to `20.0.1.0.58` from `/opt/odoo/ff-stock-transfer-20.0.1.0.58-live-014a592`.
- Live pre-upgrade backup: `/var/backups/odoo/ff-stock-transfer-live-20261224T042600Z-pre-20.0.1.0.58` (PostgreSQL custom dump, filestore archive, and Odoo config). No open transfer requests were present at preflight.
- Verified the installed live module version, active Odoo service, and local HTTP health endpoint. Live authenticated warehouse-role UI flow was not exercised.

## 2026-12-24 — 20.0.1.0.61 stock balance Excel export

- Added list actions to export selected balances or all results matching the current search. Export uses the caller's report access rules and creates a temporary private download record.
- The workbook includes warehouse, product, identifiers, units, stock and forecast quantities. Numeric values remain numeric; text is written as text.
- Deployment is limited to the test database. GitHub and live publication are separate steps.

## 2026-12-24 — 20.0.1.0.62 test deployment

- Added multiple request warehouses per user, warehouse-scoped stock balances and a warehouse search panel.
- Added Excel export for selected or filtered balances. Fixed Odoo 20 binary storage using `BinaryBytes` and linked Arabic action translations.
- Upgraded `aghsan_test` after a database and filestore backup. The service and health endpoint passed.
- Generated and opened both Excel workbooks through the ORM in a rolled-back transaction. Confirmed Arabic action names and a report column label. Browser download was not verified.
- Compared all tracked addon files with the deployed test release before publishing.

## 2026-12-29 — 20.0.1.0.65 shipment line editing and report fix

- The test server traceback showed QWeb rejecting field widgets on table cells. Move field rendering into spans within the cells.
- Allow source warehouse users to revise or delete existing lines while submitted and before stock operations exist. Reset prepared quantity on line changes and record changes in request history.
- The first focused test exposed missing delete access. Added source-scoped delete access with the workflow guard retained.
- Upgraded the test database after database, filestore and configuration backups. Focused ORM test passed for source edits, deletion, unauthorized edits, completed-state protection and HTML report rendering.
- Test service and HTTP health passed. Live was not upgraded. Browser interaction and PDF generation were not verified.

## 2027-01-02 — 20.0.1.0.73 request-line keyboard entry

- Added a scoped many2one field widget for draft transfer request product and requested-unit cells. Enter after keyboard selection advances product to unit and unit to quantity; Enter on a closed unit dropdown opens it. Quantity Enter retains Odoo's standard next-row behavior and moves focus to the next row's product.
- Loaded the widget in the backend asset bundle and limited its use to the draft request line list.
- Training UI verified product-to-unit, unit dropdown opening and selection, quantity focus, and next-row creation. Production remains unchanged.
