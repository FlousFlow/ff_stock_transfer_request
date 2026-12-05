# Audit remediation 20.0.1.0.13–14

Source-level changes: explicit wizard quantities, UoM normalization, request locks, draft-only edits, dedicated transit locations for new shipments, native move origin links, directional returns, open receipt discrepancies, recurring root-only reorders, company-scoped permissions and regression assertions.

Runtime verification is pending. Existing transit stock was not moved; the migration infers the original transit location only from unambiguous completed shipments. Review legacy shared transit stock before validating further receipts. The new unique constraint requires an audit of existing duplicate lines before upgrading. Partial tracked receipt still needs a native lot/serial selection workflow. Inventory managers retain standard inventory rights. No customer databases were upgraded.
