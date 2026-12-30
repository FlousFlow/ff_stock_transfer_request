/** @odoo-module **/
import { patch } from "@web/core/utils/patch";
import { PosStore } from "@point_of_sale/app/services/pos_store";

patch(PosStore.prototype, {
    async postSyncAllOrders(orders) {
        const result = await super.postSyncAllOrders(...arguments);
        try {
            this.ffStockOrders ??= new Set();
            for (const order of orders || []) {
                if (this.ffStockOrders.has(order.uuid) || !["paid", "done", "invoiced"].includes(order.state)) continue;
                for (const line of order.lines || []) {
                    const product = line.product_id?.product_tmpl_id;
                    if (product && typeof product.free_qty === "number") {
                        product.ff_pos_qty = (product.ff_pos_qty ?? product.free_qty) - line.qty;
                    }
                }
                this.ffStockOrders.add(order.uuid);
            }
        } catch (error) {
            console.warn("Stock display update skipped", error);
        }
        return result;
    },
});
