/** @odoo-module **/

import { registry } from "@web/core/registry";
import {
    buildM2OFieldDescription,
    Many2OneField,
} from "@web/views/fields/many2one/many2one_field";
import { FloatField } from "@web/views/fields/float/float_field";

const NEXT_FIELD_BY_NAME = {
    product_id: "uom_id",
    uom_id: "requested_qty",
};

export class TransferRequestKeyboardMany2OneField extends Many2OneField {
    static template = "ff_stock_transfer_request.TransferRequestKeyboardMany2OneField";

    enterKeyPending = false;

    onFieldKeydownCapture(event) {
        if (event.key !== "Enter") {
            this.enterKeyPending = false;
            return;
        }

        if (
            this.props.name === "uom_id" &&
            event.target instanceof HTMLInputElement &&
            event.target.getAttribute("aria-expanded") !== "true"
        ) {
            event.preventDefault();
            event.stopPropagation();
            this.enterKeyPending = false;
            event.target.click();
            return;
        }

        this.enterKeyPending = true;
    }

    onFieldPointerdownCapture() {
        this.enterKeyPending = false;
    }

    get m2oProps() {
        const props = super.m2oProps;
        const nextField = NEXT_FIELD_BY_NAME[this.props.name];
        if (!nextField) {
            return props;
        }

        return {
            ...props,
            update: async (...args) => {
                const rowId = this.enterKeyPending
                    ? document.activeElement?.closest(".o_data_row")?.dataset.id
                    : null;
                this.enterKeyPending = false;

                const result = await props.update(...args);
                if (!rowId) {
                    return result;
                }

                await new Promise((resolve) => requestAnimationFrame(resolve));
                const row = [...document.querySelectorAll(".o_data_row")].find(
                    (candidate) => candidate.dataset.id === rowId
                );
                const targetCell = [...(row?.querySelectorAll("td.o_data_cell") || [])].find(
                    (cell) => cell.getAttribute("name") === nextField
                );
                const target = targetCell?.querySelector(
                    "input:not([disabled]):not([readonly])"
                );
                (target || targetCell)?.focus();

                return result;
            },
        };
    }
}

registry.category("fields").add(
    "ff_transfer_request_keyboard_m2o",
    buildM2OFieldDescription(TransferRequestKeyboardMany2OneField)
);

export class TransferRequestKeyboardFloatField extends FloatField {
    static template = "ff_stock_transfer_request.TransferRequestKeyboardFloatField";
    static components = { FloatField };

    onQuantityKeydownCapture(event) {
        if (event.key !== "Enter" || this.props.name !== "requested_qty") {
            return;
        }
        const row = event.target.closest(".o_data_row");
        const initialRows = [...document.querySelectorAll(".o_data_row")];
        const rowIndex = initialRows.indexOf(row);
        if (rowIndex < 0) {
            return;
        }
        requestAnimationFrame(() => requestAnimationFrame(() => {
            const rows = [...document.querySelectorAll(".o_data_row")];
            const nextRow = rows[rowIndex + 1];
            const productCell = nextRow?.querySelector('td.o_data_cell[name="product_id"]');
            const productInput = productCell?.querySelector("input:not([disabled]):not([readonly])");
            (productInput || productCell)?.focus();
        }));
    }
}
const floatFieldDescription = registry.category("fields").get("float");
registry.category("fields").add("ff_transfer_request_keyboard_float", {
    ...floatFieldDescription,
    component: TransferRequestKeyboardFloatField,
});
