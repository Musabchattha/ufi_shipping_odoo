import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { formatCurrency } from "@web/core/currency";

/**
 * UFI dashboard: KPI tiles, the car journey pipeline, bookings closing soon,
 * today's trips and gross profit per month. Every number opens the matching list.
 */
export class UfiDashboard extends Component {
    static template = "ufi_shipping.Dashboard";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.actionService = useService("action");
        this.state = useState({ data: null, loading: true });
        onWillStart(() => this.load());
    }

    async load() {
        this.state.loading = true;
        this.state.data = await this.orm.call("ufi.dashboard", "get_data", []);
        this.state.loading = false;
    }

    open(action) {
        if (action) {
            this.actionService.doAction(action);
        }
    }

    openRecord(model, id) {
        this.actionService.doAction({
            type: "ir.actions.act_window",
            res_model: model,
            res_id: id,
            views: [[false, "form"]],
        });
    }

    money(value, short = true) {
        return formatCurrency(value || 0, this.state.data.currency_id, {
            humanReadable: short && Math.abs(value) >= 100000,
        });
    }

    tileValue(tile) {
        return tile.money ? this.money(tile.value) : tile.value;
    }

    get journeyMax() {
        const counts = (this.state.data.journey || []).map((s) => s.count);
        return Math.max(1, ...counts);
    }

    get portMax() {
        return Math.max(1, ...(this.state.data.ports || []).map((p) => p.count));
    }

    get profitMax() {
        const values = (this.state.data.profit || []).flatMap((m) => [m.revenue, m.cost]);
        return Math.max(1, ...values);
    }

    get hasProfit() {
        return (this.state.data.profit || []).some((m) => m.revenue || m.cost);
    }

    pct(value, max) {
        return Math.max(2, Math.round((value * 100) / max));
    }

    cutoffClass(booking) {
        return {
            passed: "text-bg-danger",
            soon: "text-bg-warning",
            ok: "text-bg-light border",
        }[booking.status] || "text-bg-light border";
    }

    cutoffLabel(booking) {
        if (booking.days === null) {
            return "no cut-off";
        }
        if (booking.days < 0) {
            return "passed";
        }
        return booking.days === 0 ? "today" : `in ${booking.days} d`;
    }

    fillClass(booking) {
        if (booking.percent >= 100) {
            return "bg-success";
        }
        return booking.percent >= 50 ? "bg-primary" : "bg-warning";
    }
}

registry.category("actions").add("ufi_dashboard", UfiDashboard);
