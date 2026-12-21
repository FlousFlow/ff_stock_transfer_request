# FF Stock Transfer Request

`ff_stock_transfer_request` adds a controlled branch replenishment workflow to Odoo 20 Community. It uses the native stock picking, moves, reservations, validation, and transit location for every physical stock movement. It does not modify Odoo core or write stock quants directly.

## Workflow

1. A branch requester creates a request and selects an authorized POS branch. Its destination warehouse is derived from the standard POS stock configuration.
2. A source-warehouse officer reviews the request and ships the full requested amount or a smaller final amount. The officer can decline before shipment and must enter a reason.
3. The addon creates and validates a native shipment from the configured main warehouse to transit. It sends an Odoo activity to the receiving users assigned to that POS.
4. A receiver records the actual quantities received. If they differ from the shipment, the receiver must enter a reason. The addon creates a native receipt for the actual quantity. Outstanding stock remains in an explicit discrepancy state and may be received later.
5. Requested, shipped, received, pending, and discrepancy quantities remain visible on the request; each linked picking is traceable.

Tracked products use native stock reservations. The receipt wizard shows the shipped lots/serials and requires actual quantity by lot/serial. The server validates and reserves precisely the selected lots. A failed validation rolls back the transfer. This flow requires runtime validation before deployment.

## Configuration

1. Install the addon. Dependencies are `stock`, `point_of_sale`, `pos_stock`, and `mail`.
2. In Inventory settings → Stock Transfer Requests, select the main source warehouse and optional transit location for the current company.
3. On the source warehouse, assign **Transfer Request Officers**. They can review, ship, and decline requests from that warehouse.
4. On each Point of Sale configuration, assign **Transfer Request Users** and **Transfer Request Receivers**. These lists work even when staff have no Odoo Default Warehouse set.
5. Assign each employee the matching addon role under Users → Access Rights: Request User, Warehouse Officer, Receiving User, or Warehouse Manager.

The addon roles stay separate from general Inventory roles. Addon users have only the stock operation permissions needed for linked requests. The standard Transfers menus are hidden for users with any addon role; standard Inventory menus remain available to other users. This changes menu visibility only and preserves Odoo's stock models and native operations.

## Security and data preservation

- Server-side checks and record rules scope requesters and receivers to POS assignments and officers to their configured source warehouse.
- New requests always use that company's configured main warehouse as their source; creating a request is blocked until one is configured, and a client cannot submit from an arbitrary warehouse.
- Historical requests remain valid without a POS link. Upgrade migration assigns a POS only when there is one unambiguous active POS for the destination warehouse, and migrates old default-warehouse assignments to the new explicit mappings.
- Actual received quantities are validated against shipped quantities. A discrepancy reason is required when there is a shortage or overage. New shipments use a dedicated child transit location per request. Unreceived stock remains there for follow-up; the addon does not silently scrap stock or post an accounting adjustment.
- Product requests cannot contain duplicate product lines.

## Verification

The automated suite covers unassigned staff mapped through POS, unauthorized POS selection, requester draft submission, warehouse officer assignment, partial shipment, native shipment and receipt pickings, activities to warehouse and branch users, discrepancy closure, mandatory decline reason, and module-scoped hiding of the standard Transfers menu.

## Compatibility

- Odoo: 20.0 Community
- License: LGPL-3
- Maintainer: Flous Flow — https://flousflow.com


### Discrepancy settlement
A warehouse manager may return outstanding goods to the original source or explicitly approve inventory loss, with a mandatory reason. The wizard starts with zero quantities, requires actual lots/serials for tracked products, and records separate returned/lost quantities. Loss uses Odoo 20 native `stock.move.action_scrap`; no automatic write-off occurs. Legacy shared transit stock is blocked from automated settlement until reconciled; this version does not redistribute legacy stock. Runtime tests are required before deployment.

Assignment changes require the Transfer Request Manager role and company membership validation. Native Inventory managers who also hold the request-manager role retain native menu access. Operational users still have the controlled request UI; menu visibility is not an access-control boundary.

Native returns on request-linked pickings require the transfer manager role and normal Inventory permissions. Exchanges are handled as new requests. Shipment and receipt must be confirmed by different operational users; this intentionally enforces segregation of duties.


### Operational UX
The Requests menu opens a role-specific default filter; users may remove it to browse their authorized history. Single assigned branches are preselected. Draft entry shows product, unit and quantity only. Shipment and receipt wizards display requested/available/actual or outstanding/actual/difference quantities. The manager-only settlement view starts at zero. All stock execution remains server-validated. The interface uses standard Odoo XML, native widgets and transient models; no custom JavaScript.


### Warehouse-based staff assignment (20.0.1.0.22)
Assign each employee's standard Default Warehouse (`res.users.property_warehouse_id`, provided by sale_stock) per company. The request user and receiver operate only at their assigned branch warehouse; the officer operates only at their assigned source warehouse. Managers can select a branch and oversee allowed companies. Switch to the relevant company before operational work. POS assignment and warehouse officer mapping screens are disabled, and no POS selection is required. Historical POS references and dependencies are retained for migration compatibility only. Existing assignments are not automatically copied into the authorization field: review and set users' Default Warehouse before upgrading. No historical stock moves or request destinations are changed.


### Direct shipment preparation (20.0.1.0.24)
Assigned source officers see stock-unit requested, unreserved available, editable quantity to ship, and unshipped quantity directly on the submitted request. Quantities initially start at zero; Fill Available Quantities is optional and does not post stock. Confirm Shipment validates only the explicitly prepared quantities against current availability and the original request. Original request lines cannot be changed, added or removed during preparation. The standard native picking and receipt process remains unchanged. Older submitted requests also start with zero prepared quantities after upgrade.


### Workflow task and notification management (20.0.1.0.25)
Dedicated automated activities are synchronized by workflow stage, including staffing fallback and overdue review (requested delivery date). Manual To Dos are not touched. Direct notifications are sent to eligible recipients through standard Odoo mail notifications according to their preferences. Shipment preparation is claimed on first edit/fill, released explicitly by its owner or manager. Receipt starts at zero and Receive All is explicit. A completed short shipment can generate one linked draft for its unshipped quantities in stock units. Existing generic legacy To Do activities are retained for administrator review, as they cannot be reliably distinguished from other manual/automated work.


### Warehouse queues, lot confirmation and printed transfer statement (20.0.1.0.26)
Role-based submenu entries open native filtered request lists. The main request remains the only preparation screen; tracked products open a lot confirmation dialog only when needed, using native quant reservation suggestions and requiring exact prepared totals. No reservation is posted until confirmation; stock and selected lots are checked again at validation. A standard QWeb statement is available directly from the request, showing the shipment or receipt stage and stock-unit quantities. Physical printing and browser layout require field verification.


### Transfer performance analysis (20.0.1.0.28)
Manager-only native Pivot, Graph and List under Requests. Live SQL view, one row per request; uses completed stock movements, native return ancestry and UoM conversions. Open excludes drafts and terminal states. Overdue means open with a requested delivery date before database CURRENT_DATE. Transit and discrepancy measures count requests, not mixed units. Shipment fulfillment averages the capped per-product shipped/requested ratios for each shipped request, then averages shipped requests equally. Net receipt averages per-product received/shipped ratios after confirmation. Missing timestamps or ineligible ratios are SQL NULL, excluded from averages. Durations are elapsed calendar days; completion is final receipt/settlement event on completed requests. No stock or request is mutated. Historical records with missing timestamps are excluded from duration measures.


### Unified warehouse permissions (20.0.1.0.29)
Two visible roles: User and Manager. The standard per-company Default Warehouse determines operational responsibility: the configured main warehouse prepares/ships; branch users create and receive. Drafts are private to their creator and manager, while submitted requests are shared among users of the relevant warehouses. Warehouse-specific shipment/receipt authorization and manager-only discrepancy settlement remain enforced on the server; the same authorized user may perform both steps as of 20.0.1.0.45. No native stock menus are hidden. Legacy officer/receiver group IDs remain hidden compatibility aliases implying User; upgrade migrates direct memberships to User without altering warehouse assignments or unrelated groups. The shared Warehouse Requests menu opens a warehouse-appropriate default queue; manager retains specialized menus and reporting. Historical requests whose original source is no longer the configured main warehouse require manager intervention.


Version 20.0.1.0.30 explicitly resets module menu group membership during upgrade and supplies standard no-create views for main warehouse and unassigned users. Draft and shipment line input is restricted to the permitted fields. The migration also includes archived users. It does not change native stock group membership.


### Employee workflow UX (20.0.1.0.31)
Default My Pending Work shows source shipment work or the branch user's own drafts and outstanding branch receipts. Remove the filter for all permitted history. Missing warehouse configuration displays an actionable warning. The main request shows the next action and shipment/receipt actors; secondary actions and due dates are moved out of the header. Completed short shipments are explicitly identified. Receipt reason is enforced on confirmation by the server, not on saving the wizard before Receive All. Already resolved or never-shipped product lines are excluded from receipt/settlement dialogs. A stale wizard must be reopened if the outstanding product set changed. Form-level regression test checks Receive All can be saved without a reason. No custom frontend code.


### Managed warehouse notifications (20.0.1.0.32)
Dedicated automated activities cannot be manually completed, deleted or rescheduled by ordinary users; complete the actual workflow action instead. Manual To Dos remain available. Titles contain reference and branch, use recipient language and distinguish partial shipment and remaining receipt. Native activity notification replaces the redundant direct shipment message for assigned recipients. Informational messages are translated per recipient. Fallback manager tasks include assignment/operation in one activity wherever possible; discrepancies use a manager review rather than duplicate manager receipt work. User and relevant group changes trigger reconciliation in affected companies; hourly reconciliation also repairs draft reorders and active dedicated tasks on terminal records. Native validated returns resynchronize workflow activities. Overdue review uses the explicitly requested delivery date; no default SLA is imposed. Standard Odoo notification preferences still determine inbox or email. Existing manual and historic generic activities are not deleted. Actual device delivery and large-volume performance need field validation.


### Controlled internal transfers (20.0.1.0.36)
The standard Internal menu and generic warehouse Internal Transfer dashboard cards are hidden while the addon is installed; dedicated native operation types remain visible. The Automatic Route Operations list provides access to native rule-generated internal work without a create button. Manual inter-warehouse and transit movements are blocked for configured companies at picking and move entry points, including validation. Native rule-generated movements and authorized request returns are retained. Companies must configure the main warehouse to activate the server guard; same-warehouse movements and external receipts/deliveries remain supported. Superuser and trusted server code remain privileged by Odoo design. Test deployment with installed manufacturing, barcode, and third-party route modules before production use.


### Stock Balances (20.0.1.0.37)
The new read-only report aggregates native stock quants in internal warehouse locations, including sublocations. Available = on hand minus reserved. Incoming in-transit quantities from transfer requests are separate: net done shipments less receipts, discrepancy returns and approved loss, in product stock UoM. Rows exist for products with warehouse quants or outstanding incoming request quantities, not a Cartesian list of all never-stocked products. Negative stock remains visible. No cross-product quantity totals are shown because UoMs may differ. Users see only their assigned warehouse in the active company, managers see allowed companies, via model-level read permissions; normal stock quant permissions are unchanged. Standard Odoo list filters and export are available. SQL report IDs are derived from existing quant or request-line IDs; do not use them as permanent external product/warehouse keys. Stock balances do not include forecast purchases or sales demand beyond reserved quantity. The report is not a valuation or physical stock count.


### Balance cache and export validation (20.0.1.0.38)
SQL report source fields are flushed before reading; cached report values are invalidated on search, read, export, native quant updates and request state refresh. The export test explicitly grants the standard Odoo export permission and checks foreign warehouse denial. Settlement tests cover return and approved loss. No additional user permissions are granted by the module.


### Warehouse reassignment security (20.0.1.0.39)
Invalidate both Odoo 20's per-record access decisions and evaluated access-domain cache when a user's default warehouse or company main warehouse changes. Tests verify that old warehouse rows and exports are denied immediately, the newly assigned warehouse is available, and removing the assignment denies all balance rows. Main warehouse changes also resynchronize workflow activities.


### Request directly from stock balances (20.0.1.0.41)
Select products in Stock Balances and choose **Create Stock Transfer Request** from the standard list Action menu. A single regular editable draft is created for the selected branch, using its company main warehouse. Negative available quantities suggest the shortage (rounded in the stock UoM; serial-tracked quantities round up to whole units), otherwise one stock unit is suggested. Incoming quantities remain separate; adjust the proposed quantities before submission. This action creates a saved draft, never submits, reserves or moves stock. Only one active branch in the current company can be selected. Archived items, foreign or stale selections, main warehouse rows, and unauthorized callers are rejected. Managers may request for a permitted branch, after switching to its company. Normal create and workflow permissions are unchanged.


### Accounting for transfer losses (20.0.1.0.42)
Inventory > Configuration > Settings > Stock Transfer Requests > Transfer Loss Account: configure an active expense, other expense or cost of revenue account belonging to the company. The module depends on native stock_account. Approved loss uses a dedicated company inventory-loss location with the chosen valuation account, not the shared scrap location. Perpetual valuation posts using native stock move valuation and the company stock journal; periodic valuation follows native stock closing. No manual duplicate journal entries. Changing the configured account creates a new dedicated location and leaves historical movements on their original account location. Loss settlement is blocked if required accounting setup is missing. The settlement form offers only return and loss; receipt is a separate action.


### Duplicate request warning and withdrawal (20.0.1.0.44)
Submitting a draft checks other readable open requests for the same company, branch and products. The standard confirmation dialog appears only if outstanding supply exists; quantities are expressed in the product stock UoM, separating unshipped and in-transit amounts. Private drafts and completed/declined/cancelled requests are excluded. Acknowledgement is advisory and recorded in chatter; no new authority is granted. The requesting employee or authorized manager can withdraw a submitted request to draft only before preparation has ever been claimed (and with no prepared quantities or native stock operations). Activities are reconciled and the submission actor/time cleared; chatter retains the withdrawal. Releasing preparation does not make a request withdrawable again. Existing historical zero-quantity preparations released before upgrade may not have evidence of prior preparation. No forecast quantities, return-confirmation flow or additional SLA settings were added.


### Authorized same-user shipment and receipt (20.0.1.0.45)
Shipment and receipt no longer require different users. Server checks, receipt dialogs, list filters, staffing checks and workflow activity assignment no longer exclude the shipper. Warehouse-based role authorization, company boundaries, actual quantities, discrepancy manager approval and audit fields are unchanged. An authorized manager may ship and then receive the same request. A regular employee still requires permission for the relevant warehouse at each step. Existing managed activities reconcile through the normal activity synchronization process. This deliberately removes the mandatory segregation-of-duties control.

### Source warehouse selection with visibility restrictions

Request users can select an active source warehouse in the request company
even when its stock warehouse record is hidden by warehouse visibility rules.
The selector exposes warehouse identification only. Inventory balances,
locations and operations retain their existing access restrictions. The
source must differ from the assigned destination.

### Forecast transfer drafts (20.0.1.0.51)

Stock Balances now includes active storable products even when no quant exists
in a warehouse. The forecast uses completed internal-to-customer movements
less customer returns in the configured history window. It is a movement-based
demand estimate; stockouts and missing historical movements can understate
demand. It does not model seasonality or future promotions.

Configure history, coverage and safety days in Inventory > Configuration >
Settings > Stock Transfer Requests. Defaults are 30, 14 and 4 days.
The target is average daily net sales multiplied by coverage plus safety days.
Suggested transfer = max(0, target - available - in-transit - unshipped open
requests), rounded up to Product Unit precision (whole units for serials).
Draft requests count as open to avoid duplicate suggestions. The source
warehouse may ship partially through the normal workflow.

In Stock Balances, filter **Forecast Transfer Needed**, select rows from one
warehouse and choose **Create Forecast Transfer Draft**. This creates an
editable draft, without reserving or moving stock. The existing manual action
remains available.

For daily automatic drafts, enable **Automatic Forecast Drafts** on each
destination warehouse and select a **Forecast Requester**. The requester
must have the transfer user role and that warehouse as their assigned
warehouse in the company. The scheduler creates drafts only and skips
unconfigured warehouses and the main source. Automatic drafts are disabled
by default. Check the scheduled action and Odoo logs for failures.

### Bulk opening targets (20.0.1.0.52)

Managers can open Stock Transfer Requests > Forecast Category Targets and
enter or import category targets using Odoo's standard list import. Leave
warehouse empty for a company-wide target. A more specific category takes
precedence, followed by a warehouse-specific target for the same category.
Targets apply to child categories and use each product's own stock unit.
A mixed-unit category therefore applies the same number in each stock unit.
Use separate categories or warehouse overrides when quantities differ.

With no net sales, the opening target is used. As distinct selling days
accumulate inside the history window, the target blends linearly toward
the historical forecast. The default is 14 selling days for full weight,
configurable in Inventory settings. Products without a matching target
continue to use the historical forecast. Available stock, incoming transfers
and open requests are deducted after blending. Import only target rules;
no per-product setup is required.
