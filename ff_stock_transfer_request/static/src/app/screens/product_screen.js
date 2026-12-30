/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { ProductScreen } from "@point_of_sale/app/screens/product_screen/product_screen";

patch(ProductScreen.prototype, {
    getProductStockQty(product) {
        this.pos.ffStockVersion;
        return product.ff_pos_available_qty ?? product.free_qty ?? product.qty_available;
    },
});
