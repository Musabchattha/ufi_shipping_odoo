import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

/**
 * UFI main menu: one card per area the user's role can open. Each line opens its list;
 * the badge shows the work waiting there.
 */
export class UfiHome extends Component {
    static template = "ufi_shipping.Home";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.actionService = useService("action");
        this.state = useState({ data: null, chassis: "" });
        onWillStart(() => this.load());
    }

    async load() {
        this.state.data = await this.orm.call("ufi.home", "get_menu", []);
    }

    /** Open a screen; after a popup is closed the numbers are read again. */
    start(action) {
        this.actionService.doAction(action, { onClose: () => this.load() });
    }

    open(item) {
        this.start(item.action_id);
    }

    openArea(area) {
        if (area.items.length) {
            this.open(area.items[0]);
        }
    }

    findCar(ev) {
        ev.preventDefault();
        const text = this.state.chassis.trim();
        if (!text) {
            return;
        }
        this.actionService.doAction({
            type: "ir.actions.act_window",
            name: `Cars: ${text}`,
            res_model: "ufi.vehicle",
            domain: ["|", "|", ["chassis_number", "ilike", text], ["lot_number", "ilike", text], ["partner_id", "ilike", text]],
            context: { active_test: false },
            views: [[false, "list"], [false, "kanban"], [false, "form"]],
        });
    }
}

registry.category("actions").add("ufi_home", UfiHome);
