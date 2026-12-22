"""Data for the UFI dashboard screen (Dashboard > Overview). Each tile and chart only shows what the
user's role may read; a click opens the matching list."""
from datetime import timedelta

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models

from .ui import window
from .vehicle import JOURNEY

LIST_KANBAN = [[False, "list"], [False, "kanban"], [False, "form"]]


def _action(name, model, domain, context=None, views=None):
    action = window(name, model, domain, context)
    action["views"] = views or [[False, "list"], [False, "form"]]
    action.pop("view_mode", None)
    return action


class UfiDashboard(models.AbstractModel):
    _name = "ufi.dashboard"
    _description = "UFI dashboard data"

    def _can(self, model):
        return self.env[model].has_access("read")

    @api.model
    def get_data(self):
        env = self.env
        now = fields.Datetime.now()
        today = fields.Date.context_today(self)
        company = env.company
        warn_days = company.ufi_vanning_check_days or 2
        tiles, data = [], {"currency_id": company.currency_id.id}

        def tile(key, label, value, sub, icon, tone, action, money=False):
            tiles.append({"key": key, "label": label, "value": value, "sub": sub, "icon": icon,
                          "tone": tone, "action": action, "money": money})

        Vehicle = env["ufi.vehicle"]
        if self._can("ufi.vehicle"):
            in_yard = [("state", "in", ("in_yard", "ready"))]
            tile("yard", "Cars in yard", Vehicle.search_count(in_yard),
                 "in yard or ready for vanning", "fa-car", "blue",
                 _action("Cars in yard", "ufi.vehicle", in_yard, views=LIST_KANBAN))
            ready = [("state", "in", ("in_yard", "ready")), ("booking_id", "=", False),
                     ("export_papers_ready", "=", True)]
            tile("ready", "Ready, no booking", Vehicle.search_count(ready),
                 "papers ready, waiting for a container", "fa-check-square-o", "green",
                 _action("Ready for vanning, no booking", "ufi.vehicle", ready,
                         {"search_default_group_port": 1}))
            failed = [("inspection_failed", "=", True), ("state", "!=", "closed")]
            tile("failed", "Failed inspection", Vehicle.search_count(failed),
                 "flag only, can still ship", "fa-exclamation-triangle", "red",
                 _action("Failed inspection", "ufi.vehicle", failed, views=LIST_KANBAN))
            counts = dict(Vehicle._read_group([], ["state"], ["__count"]))
            data["journey"] = [{"state": key, "label": label, "count": counts.get(key, 0),
                                "action": _action(label, "ufi.vehicle", [("state", "=", key)],
                                                  views=LIST_KANBAN)}
                               for key, label in JOURNEY if key != "closed"]
            ports = Vehicle._read_group([("state", "not in", ("closed",)), ("destination_port_id", "!=", False)],
                                        ["destination_port_id"], ["__count"], order="__count desc", limit=6)
            data["ports"] = [{"label": port.name, "count": count,
                              "action": _action(f"Cars for {port.name}", "ufi.vehicle",
                                                [("destination_port_id", "=", port.id), ("state", "!=", "closed")],
                                                views=LIST_KANBAN)}
                             for port, count in ports]

        Booking = env["ufi.booking"]
        if self._can("ufi.booking"):
            filling = [("state", "in", ("open", "vanning")), ("booking_type", "=", "container")]
            open_bookings = Booking.search(filling, order="cutoff asc, id")
            free = sum(open_bookings.mapped("free_places"))
            tile("free", "Free car places", free,
                 f"in {len(open_bookings)} open container(s)", "fa-cube", "teal",
                 _action("Free space", "ufi.booking", filling + [("free_places", ">", 0)],
                         views=[[False, "kanban"], [False, "list"], [False, "form"]]))
            soon = filling + [("cutoff", "!=", False), ("cutoff", "<=", now + timedelta(days=warn_days))]
            tile("cutoff", "Cut-off soon", Booking.search_count(soon),
                 f"within {warn_days} days or passed", "fa-clock-o", "orange",
                 _action("Cut-off soon", "ufi.booking", soon))
            held = [("bl_number", "!=", False), ("bl_released", "=", False), ("state", "!=", "cancel")]
            tile("bl", "B/L held", Booking.search_count(held), "waiting for payment or approval",
                 "fa-lock", "purple", _action("B/L held", "ufi.booking", held))
            data["bookings"] = [{
                "id": b.id, "name": b.display_name, "port": b.pod_id.name or "", "carrier": b.carrier_id.name or "",
                "cutoff": fields.Datetime.context_timestamp(self, b.cutoff).strftime("%d %b") if b.cutoff else "",
                "days": b.days_to_cutoff if b.cutoff else None, "cars": b.car_count, "max": b.max_cars,
                "percent": b.fill_percent, "status": b.cutoff_status,
            } for b in open_bookings[:7]]

        if self._can("ufi.trip"):
            start = fields.Datetime.to_datetime(today)
            todays = [("date_start", ">=", start), ("date_start", "<", start + timedelta(days=1)),
                      ("state", "not in", ("cancel", "draft"))]
            trips = env["ufi.trip"].search(todays, order="date_start", limit=7)
            tile("trips", "Trips today", env["ufi.trip"].search_count(todays),
                 "pickups, truck trips and drayage", "fa-truck", "blue",
                 _action("Trips today", "ufi.trip", todays,
                         views=[[False, "kanban"], [False, "list"], [False, "calendar"], [False, "form"]]))
            types = dict(env["ufi.trip"]._fields["trip_type"].selection)
            states = dict(env["ufi.trip"]._fields["state"].selection)
            data["trips"] = [{
                "id": t.id, "name": t.name, "type": t.trip_type, "type_label": types.get(t.trip_type),
                "time": fields.Datetime.context_timestamp(self, t.date_start).strftime("%H:%M"),
                "driver": t.driver_id.name or t.vendor_id.name or "", "cars": t.car_count,
                "state": t.state, "state_label": states.get(t.state),
            } for t in trips]

        money_roles = any(env.user.has_group(f"ufi_shipping.group_ufi_{g}") for g in ("accounts", "management"))
        if self._can("ufi.charge") and money_roles:
            to_inv = [("state", "=", "to_invoice")]
            groups = env["ufi.charge"]._read_group(to_inv, [], ["amount:sum", "__count"])
            amount, count = groups[0] if groups else (0, 0)
            tile("charges", "To invoice", amount or 0, f"{count} line(s) waiting", "fa-file-text-o", "green",
                 _action("Lines to invoice", "ufi.charge", to_inv, {"search_default_group_partner": 1}),
                 money=True)

        if self._can("account.move") and env.user.has_group("account.group_account_invoice"):
            overdue = [("move_type", "=", "out_invoice"), ("state", "=", "posted"),
                       ("payment_state", "in", ("not_paid", "partial")), ("invoice_date_due", "<", today)]
            groups = env["account.move"]._read_group(overdue, [], ["amount_residual_signed:sum", "__count"])
            amount, count = groups[0] if groups else (0, 0)
            tile("overdue", "Overdue invoices", amount or 0, f"{count} invoice(s) past due", "fa-hourglass-end",
                 "red", _action("Overdue invoices", "account.move", overdue), money=True)

        if self._can("ufi.complaint"):
            open_c = [("stage", "in", ("new", "in_progress"))]
            overdue_c = env["ufi.complaint"].search_count(open_c + [("overdue", "=", True)])
            tile("complaints", "Open complaints", env["ufi.complaint"].search_count(open_c),
                 f"{overdue_c} past answer time", "fa-comments-o", "orange" if overdue_c else "teal",
                 _action("Open complaints", "ufi.complaint", open_c,
                         views=[[False, "kanban"], [False, "list"], [False, "form"]]))

        wip_account = company.ufi_wip_account_id
        if money_roles and wip_account and self._can("account.move.line"):
            wip_domain = [("account_id", "=", wip_account.id), ("parent_state", "=", "posted")]
            groups = env["account.move.line"]._read_group(wip_domain, [], ["balance:sum"])
            tile("wip", "Shipment costs in progress", (groups[0][0] if groups else 0) or 0,
                 "carrier cost not yet on cars (WIP)", "fa-archive", "purple",
                 _action("Shipment costs in progress (WIP)", "account.move.line", wip_domain,
                         {"group_by": ["ufi_booking_id"]}), money=True)

        data["attention"] = self._attention(now, warn_days, money_roles)[:9]

        if self._can("ufi.profit.report") and money_roles:
            first = today.replace(day=1) - relativedelta(months=5)
            rows = env["ufi.profit.report"]._read_group(
                [("date", ">=", first)], ["date:month"], ["revenue:sum", "cost:sum"])
            by_month = {month.strftime("%Y-%m"): (rev, cost) for month, rev, cost in rows}
            months = []
            for i in range(6):
                month = first + relativedelta(months=i)
                rev, cost = by_month.get(month.strftime("%Y-%m"), (0.0, 0.0))
                months.append({"label": month.strftime("%b"), "revenue": rev, "cost": cost, "profit": rev - cost})
            data["profit"] = months

        data["tiles"] = tiles
        data["today"] = today.strftime("%A %d %B %Y")
        data["user"] = env.user.name
        data["company"] = company.name
        return data

    def _attention(self, now, warn_days, money_roles):
        """Short list of things someone should act on today, most urgent first."""
        env = self.env
        items = []

        def add(tag, tone, text, action):
            items.append({"tag": tag, "tone": tone, "text": text, "action": action})

        if self._can("ufi.booking"):
            soon = env["ufi.booking"].search([
                ("state", "in", ("open", "vanning")), ("cutoff", "!=", False),
                ("cutoff", "<=", now + timedelta(days=warn_days))], order="cutoff", limit=3)
            for b in soon:
                when = "has passed" if b.days_to_cutoff < 0 else (
                    "is today" if b.days_to_cutoff == 0 else f"in {b.days_to_cutoff} day(s)")
                free = f", {b.free_places} place(s) free" if b.booking_type == "container" else ""
                add("Cut-off", "orange", f"{b.display_name} {b.pod_id.name or ''}: cut-off {when}{free}",
                    _action(b.display_name, "ufi.booking", [("id", "=", b.id)], views=[[False, "form"]]) | {"res_id": b.id})
            held = env["ufi.booking"].search([("bl_number", "!=", False), ("bl_released", "=", False),
                                              ("state", "!=", "cancel")], limit=2)
            for b in held:
                add("B/L held", "red", f"{b.display_name}: B/L of " + (", ".join(
                        b.house_bl_ids.filtered(lambda h: h.state == "issued").partner_id.mapped("name"))
                        or b.bl_number) + " waits for payment or approval",
                    _action(b.display_name, "ufi.booking", [("id", "=", b.id)], views=[[False, "form"]]) | {"res_id": b.id})
        if self._can("ufi.vehicle"):
            failed = env["ufi.vehicle"].search([("inspection_failed", "=", True), ("state", "!=", "closed")], limit=2)
            for car in failed:
                todo = {"repair": "fix the car, then re-inspect", "repairing": "repair in progress","reinspect": "repair done, book the re-inspection",
                        "booked": "re-inspection booked"}.get(car.inspection_follow_up, "warning only")
                add("Inspection", "red", f"{car.chassis_number} failed inspection: {todo}",
                    _action(car.chassis_number, "ufi.vehicle", [("id", "=", car.id)],
                            views=[[False, "form"]]) | {"res_id": car.id})
        if self._can("ufi.yard.stay"):
            Stay = env["ufi.yard.stay"]
            unexpected = Stay.search([("unexpected", "=", True), ("state", "=", "in")])
            if unexpected:
                add("Gate", "orange", f"{len(unexpected)} car(s) arrived at the yard without being expected",
                    _action("Unexpected arrivals", "ufi.yard.stay", [("id", "in", unexpected.ids)]))
            parked = Stay.search([("state", "=", "in")]).filtered(lambda st: st.chargeable_days > 0)
            if parked:
                add("Parking", "orange", f"{len(parked)} car(s) past their free parking days",
                    _action("Past free days", "ufi.yard.stay", [("id", "in", parked.ids)],
                            views=[[False, "kanban"], [False, "list"], [False, "form"]]))
        if self._can("ufi.complaint"):
            late = env["ufi.complaint"].search([("overdue", "=", True), ("stage", "in", ("new", "in_progress"))])
            if late:
                add("Complaint", "red", f"{len(late)} complaint(s) past the answer deadline",
                    _action("Complaints past answer time", "ufi.complaint", [("id", "in", late.ids)]))
        if self._can("ufi.driver"):
            drivers = env["ufi.driver"].search([("licence_expiry", "!=", False),
                                                ("company_id", "in", env.companies.ids + [False])]).filtered(
                lambda d: d.licence_state != "ok")
            for d in drivers[:2]:
                add("Licence", "blue", f"Driver {d.name}: licence expires {d.licence_expiry}",
                    _action(d.name, "ufi.driver", [("id", "=", d.id)], views=[[False, "form"]]) | {"res_id": d.id})
        if self._can("ufi.fleet.unit"):
            units = env["ufi.fleet.unit"].search([("company_id", "in", env.companies.ids + [False])]).filtered(lambda u: u.expiry_state != "ok")
            for u in units[:2]:
                add("Truck", "blue", f"{u.code}: shaken or insurance expiring or expired",
                    _action(u.code, "ufi.fleet.unit", [("id", "=", u.id)], views=[[False, "form"]]) | {"res_id": u.id})
        if money_roles and self._can("ufi.charge"):
            old = env["ufi.charge"].search_count([
                ("state", "=", "to_invoice"), ("date", "<", fields.Date.context_today(self) - timedelta(days=30))])
            if old:
                add("Sales", "blue", f"{old} line(s) to invoice waiting more than 30 days",
                    _action("Waiting over 30 days", "ufi.charge", [("state", "=", "to_invoice"), (
                        "date", "<", fields.Date.to_string(fields.Date.context_today(self) - timedelta(days=30)))]))
        return items
