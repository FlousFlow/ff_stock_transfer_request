/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { PosStore } from "@point_of_sale/app/services/pos_store";

patch(PosStore.prototype, {
    async processServerData() {
        await super.processServerData(...arguments);
        this.ffStockVersion = 0;
        this.ffStockAppliedOrders = new Set();
        for (const product of this.models["product.template"].getAll()) {
            product.ff_pos_available_qty = product.free_qty ?? product.qty_available;
        }
    },

    ffStockProductIdsFromOrders(orders) {
        return [...new Set(
            orders.flatMap((order) => order.lines.map((line) => line.product_id.product_tmpl_id.id))
        )];
    },

    ffStockApplyOfflineOrders(orders) {
        for (const order of orders) {
            if (
                this.ffStockAppliedOrders.has(order.uuid) ||
                !["paid", "done", "invoiced"].includes(order.state)
            ) {
                continue;
            }
            for (const line of order.lines) {
                const product = line.product_id.product_tmpl_id;
                product.ff_pos_available_qty = (product.ff_pos_available_qty ?? 0) - line.qty;
            }
            this.ffStockAppliedOrders.add(order.uuid);
        }
        this.ffStockVersion++;
    },

    async ffStockRefresh(productIds) {
        if (!productIds.length || this.data.network.offline) {
            return;
        }
        const quantities = await this.data.call("product.template", "get_pos_stock_quantities", [
            productIds,
            this.config.id,
        ]);
        for (const [id, quantity] of Object.entries(quantities)) {
            const product = this.models["product.template"].get(Number(id));
            if (product) {
                product.ff_pos_available_qty = quantity.free_qty ?? quantity.qty_available;
            }
        }
        this.ffStockVersion++;
    },

    async syncAllOrders(...args) {
        const options = args[0] || {};
        const pending = this.getPendingOrder();
        const candidateOrders = options.orders || [...pending.orderToCreate, ...pending.orderToUpdate];
        const result = await super.syncAllOrders(...args);
        if (result instanceof Error || !Array.isArray(result)) {
            this.ffStockApplyOfflineOrders(candidateOrders);
            return result;
        }
        try {
            await this.ffStockRefresh(this.ffStockProductIdsFromOrders(result));
        } catch (error) {
            // Stock display must never block POS order synchronization.
            console.warn("FlousFlow POS stock refresh skipped", error);
        }
        return result;
    },
});
