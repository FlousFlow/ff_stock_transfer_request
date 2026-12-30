/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { Orderline } from "@point_of_sale/app/components/orderline/orderline";

patch(Orderline.prototype, {
    get availableStockLabel() {
        const quantity = this.line.product_id?.product_tmpl_id?.ff_pos_available_qty;
        if (quantity === undefined || quantity === null) {
            return "";
        }
        return new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 }).format(quantity);
    },
});
