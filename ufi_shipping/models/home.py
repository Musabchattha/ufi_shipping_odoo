"""Main menu home screen: one card per area of the UFI Shipping app, built from the menus the user's
role can see, with a count next to the lists that hold work waiting."""
from odoo import api, models

# Look of each area card, keyed by the menu's xml id.
AREAS = {
    "menu_ufi_dashboard": ("fa-tachometer", "blue", "Today's numbers, alerts and open containers"),
    "menu_ufi_sales": ("fa-handshake-o", "purple", "Customers, complaints and freight rates"),
    "menu_ufi_vehicles": ("fa-car", "teal", "Every car and where it is in its journey"),
    "menu_ufi_transport": ("fa-truck", "orange", "Auction pickups, truck trips and drayage"),
    "menu_ufi_yard": ("fa-map-marker", "green", "Gate, parking, inspection and repair"),
    "menu_ufi_shipping": ("fa-ship", "blue", "Container bookings, vanning, RoRo and tracking"),
    "menu_ufi_billing": ("fa-money", "red", "Lines to invoice, bills, month-end and reports"),
    "menu_ufi_settings": ("fa-cogs", "grey", "Accounts, rates, ports, yards, fleet and lists"),
}

# Counts shown next to a menu (model, domain): work that is waiting, not totals.
COUNTS = {
    "menu_ufi_dashboard_journey": ("ufi.vehicle", [("state", "!=", "closed")]),
    "menu_ufi_vehicles_board": ("ufi.vehicle", [("state", "!=", "closed")]),
    "menu_ufi_sales_complaints": ("ufi.complaint", [("stage", "in", ("new", "in_progress"))]),
    "menu_ufi_transport_mine": ("ufi.trip", [("driver_id.user_id", "=", "uid"), ("state", "not in", ("done", "cancel"))]),
    "menu_ufi_transport_pickup": ("ufi.trip", [("trip_type", "=", "pickup"), ("state", "not in", ("done", "cancel"))]),
    "menu_ufi_transport_trips": ("ufi.trip", [("trip_type", "=", "truck"), ("state", "not in", ("done", "cancel"))]),
    "menu_ufi_transport_drayage": ("ufi.trip", [("trip_type", "=", "drayage"), ("state", "not in", ("done", "cancel"))]),
    "menu_ufi_yard_expected": ("ufi.yard.stay", [("state", "=", "expected")]),
    "menu_ufi_yard_parked": ("ufi.yard.stay", [("state", "=", "in")]),
    "menu_ufi_yard_inspections": ("ufi.inspection", [("result", "=", "pending")]),
    "menu_ufi_yard_repairs": ("ufi.repair", [("state", "in", ("draft", "in_progress"))]),
    "menu_ufi_yard_ready": ("ufi.vehicle", [("state", "in", ("in_yard", "ready")), ("booking_id", "=", False)]),
    "menu_ufi_shipping_ready": ("ufi.vehicle", [("state", "in", ("in_yard", "ready")), ("booking_id", "=", False)]),
    "menu_ufi_shipping_bookings": ("ufi.booking", [("state", "not in", ("done", "cancel"))]),
    "menu_ufi_shipping_free": ("ufi.booking", [("state", "in", ("open", "vanning")), ("booking_type", "=", "container"),
                                              ("free_places", ">", 0)]),
    "menu_ufi_shipping_roro": ("ufi.booking", [("booking_type", "=", "roro"), ("state", "not in", ("done", "cancel"))]),
    "menu_ufi_billing_charges": ("ufi.charge", [("state", "=", "to_invoice")]),
    "menu_ufi_billing_recycle": ("ufi.vehicle", [("recycle_refund_state", "in", ("to_claim", "claimed"))]),
}

# Short names for the counts, so a number is never a puzzle.
COUNT_HINT = {
    "ufi.vehicle": "cars", "ufi.complaint": "open", "ufi.trip": "open", "ufi.yard.stay": "cars",
    "ufi.inspection": "pending", "ufi.repair": "open", "ufi.booking": "open", "ufi.charge": "waiting",
}


def _new(model, name, context=None):
    return {"type": "ir.actions.act_window", "name": name, "res_model": model, "views": [[False, "form"]],
            "target": "current", "context": context or {}}


# "Start here" buttons: (groups, model that must be creatable, label, what it starts, icon, action or xml id)
STARTS = [
    (("management",), "ufi.vehicle", "See today's dashboard",
     "Numbers, alerts and containers closing soon, for the whole business.", "fa-tachometer",
     "ufi_shipping.action_ufi_dashboard"),
    (("sales", "operations"), "ufi.vehicle", "Register a new car",
     "A customer bought a car at auction. Start every car here.", "fa-plus-circle",
     _new("ufi.vehicle", "New car")),
    (("operations",), "ufi.trip", "Plan an auction pickup",
     "Send a driver to collect bought cars and bring them to the yard.", "fa-road",
     _new("ufi.trip", "New pickup", {"default_trip_type": "pickup"})),
    (("operations",), "ufi.trip", "Plan a truck trip",
     "Move cars by truck between auction, yard and port.", "fa-truck",
     _new("ufi.trip", "New truck trip", {"default_trip_type": "truck"})),
    (("yard",), "ufi.yard.checkin", "Check a car in at the gate",
     "A car arrived at the yard: type or scan its chassis number.", "fa-sign-in",
     "ufi_shipping.action_ufi_yard_checkin"),
    (("yard",), "ufi.inspection", "Record an inspection",
     "Enter the inspection result. If it fails, the app guides you to repair and re-inspection.", "fa-search",
     _new("ufi.inspection", "New inspection")),
    (("operations",), "ufi.booking", "Book a container",
     "Reserve space with a shipping line, then add cars until the cut-off.", "fa-cube",
     _new("ufi.booking", "New booking")),
    (("accounts",), "ufi.charge.invoice.wizard", "Invoice a customer",
     "Turn the lines waiting to be invoiced into one invoice.", "fa-file-text-o",
     "ufi_shipping.action_ufi_charge_invoice_wizard"),
    (("accounts",), "ufi.vendor.bill.wizard", "Enter a vendor's monthly bill",
     "Inspection company, workshop or trucker: one draft bill from the work they did.", "fa-file-o",
     "ufi_shipping.action_ufi_vendor_bill_wizard"),
    (("sales",), "ufi.complaint", "Log a complaint",
     "Record a customer's complaint so it is answered in time.", "fa-comment-o",
     _new("ufi.complaint", "New complaint")),
    (("driver",), "ufi.trip", "See my trips",
     "Your trips for today and the cars to collect.", "fa-truck",
     "ufi_shipping.action_ufi_trip_mine"),
]

# The way every car goes, in plain words: (states, step, who, what to do)
STEPS = [
    (("new",), "Register", "Sales", "Customer, chassis, make and model, port"),
    (("pickup",), "Pick up", "Transport", "Driver brings the car from the auction"),
    (("in_yard",), "Yard", "Yard", "Gate check-in, parking, inspection, repair"),
    (("ready",), "Ready", "Yard", "Papers ready, waiting for a container"),
    (("vanned",), "Vanning", "Shipping", "Add cars to a booking, scan them in, close"),
    (("customs", "bl"), "Customs & B/L", "Shipping", "Export cancellation and bill of lading"),
    (("payment",), "Invoice & payment", "Accounts", "Invoice the booking, release B/L when paid"),
    (("transit",), "On the way", "Shipping", "Track the ETA, close on arrival"),
]


class UfiHome(models.AbstractModel):
    _name = "ufi.home"
    _description = "UFI main menu"

    def _count(self, xmlid):
        model, domain = COUNTS.get(xmlid, (None, None))
        if not model or not self.env[model].has_access("read"):
            return None
        domain = [(f, op, self.env.uid if v == "uid" else v) for f, op, v in domain]
        return self.env[model].search_count(domain)

    @api.model
    def get_menu(self):
        """Areas and their entries the current user may open, in menu order."""
        Menu = self.env["ir.ui.menu"]
        visible = set(Menu._visible_menu_ids())
        root = self.env.ref("ufi_shipping.menu_ufi_root")
        return self._areas(root, visible)

    def _areas(self, root, visible):
        Menu = self.env["ir.ui.menu"].with_context(**{"ir.ui.menu.full_list": True})
        all_menus = Menu.search([("id", "child_of", root.id)])
        xmlid = {mid: ext.split(".", 1)[1] if ext else "" for mid, ext in all_menus.get_external_id().items()}

        def leaves(menu, prefix=""):
            out = []
            for child in menu.child_id.sorted(lambda m: (m.sequence, m.id)):
                if child.id not in visible:
                    continue
                label = f"{prefix}{child.name}"
                if child.action:
                    count = self._count(xmlid.get(child.id))
                    out.append({"id": child.id, "name": label, "action_id": child.action.id,
                                "count": count, "hint": COUNT_HINT.get(COUNTS.get(xmlid.get(child.id), ("",))[0], "")})
                out += leaves(child, f"{label} · " if not child.action else prefix)
            return out

        areas = []
        for area in Menu.browse(root.child_id.ids).sorted(lambda m: (m.sequence, m.id)):
            key = xmlid.get(area.id, "")
            if area.id not in visible or key == "menu_ufi_home":
                continue
            items = leaves(area)
            if not items:
                continue
            icon, tone, text = AREAS.get(key, ("fa-folder-open-o", "grey", ""))
            areas.append({"id": area.id, "name": area.name, "icon": icon, "tone": tone, "text": text,
                          "items": items})
        user = self.env.user
        starts = []
        for groups, model, label, text, icon, action in STARTS:
            if not any(user.has_group(f"ufi_shipping.group_ufi_{g}") for g in groups):
                continue
            if not self.env[model].has_access("read" if label in ("See my trips", "See today's dashboard") else "create"):
                continue
            if isinstance(action, str):
                action = self.env.ref(action).id
            starts.append({"label": label, "text": text, "icon": icon, "action": action})
        steps = []
        if self.env["ufi.vehicle"].has_access("read"):
            Vehicle = self.env["ufi.vehicle"]
            counts = dict(Vehicle._read_group([("state", "!=", "closed")], ["state"], ["__count"]))
            for n, (states, step, who, what) in enumerate(STEPS, 1):
                steps.append({"n": n, "label": step, "who": who, "what": what,
                              "count": sum(counts.get(st, 0) for st in states),
                              "action": {"type": "ir.actions.act_window", "name": f"Cars: {step}",
                                         "res_model": "ufi.vehicle", "domain": [("state", "in", states)],
                                         "views": [[False, "list"], [False, "kanban"], [False, "form"]]}})
        return {"user": self.env.user.name, "starts": starts, "steps": steps, "company": self.env.company.name, "areas": areas,
                "can_search_cars": self.env["ufi.vehicle"].has_access("read")}


UFI_GROUPS = ("sales", "operations", "driver", "yard", "accounts", "management", "admin")


class ResUsersUfiHome(models.Model):
    _inherit = "res.users"

    def _ufi_set_home(self):
        """UFI staff open the UFI Shipping main menu when they log in (unless they chose another home)."""
        action = self.env.ref("ufi_shipping.action_ufi_home", raise_if_not_found=False)
        if not action:
            return
        groups = self.env["res.groups"]
        for g in UFI_GROUPS:
            groups |= self.env.ref(f"ufi_shipping.group_ufi_{g}", raise_if_not_found=False) or groups
        users = self.sudo().filtered(lambda u: not u.action_id and not u.share and (u.all_group_ids & groups))
        if users:
            users.write({"action_id": action.id})

    @api.model_create_multi
    def create(self, vals_list):
        users = super().create(vals_list)
        users._ufi_set_home()
        return users

    def write(self, vals):
        res = super().write(vals)
        if "group_ids" in vals:
            self._ufi_set_home()
        return res
