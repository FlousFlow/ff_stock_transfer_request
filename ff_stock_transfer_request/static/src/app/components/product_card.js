/** @odoo-module **/

import { t } from "@odoo/owl";
import { patch } from "@web/core/utils/patch";
import { ProductCard } from "@point_of_sale/app/components/product_card/product_card";

ProductCard.props = {
    ...ProductCard.props,
    stockQty: t.or([t.number(), t.string(), t.literal(undefined)]).optional(),
};

patch(ProductCard.prototype, {
    get stockQuantityLabel() {
        const quantity = this.props.stockQty ?? this.props.product?.ff_pos_available_qty;
        if (quantity === undefined || quantity === null) {
            return "";
        }
        return typeof quantity === "number"
            ? new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 }).format(quantity)
            : quantity;
    },
});
