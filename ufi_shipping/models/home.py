"""Main menu home screen: one card per area of the UFI Shipping app, built from the menus the user's
role can see, with a count next to the lists that hold work waiting."""
from datetime import timedelta

from odoo import api, fields, models

# Look of each area card, keyed by the menu's xml id.
AREAS = {
    "menu_ufi_mytrips": ("fa-truck", "orange", "Your trips and the cars or containers to move"),
    "menu_ufi_proc_booking": ("fa-book", "blue", "Reserve containers with the shipping line: route, dates, cut-off"),
    "menu_ufi_proc_drayage": ("fa-truck", "orange", "Trip board: empties to collect, loaded containers to deliver"),
    "menu_ufi_proc_parking": ("fa-car", "green", "Cars and containers in the yard, inspections and repairs"),
    "menu_ufi_proc_vanning": ("fa-cube", "purple", "Load parked cars into a container and seal it"),
    "menu_ufi_proc_money": ("fa-file-text-o", "teal", "Carrier bill and WIP, customer invoices, B/Ls, vendor bills"),
    "menu_ufi_contacts": ("fa-address-book", "grey", "Customers, shipping lines, forwarders, vendors, complaints"),
    "menu_ufi_reports": ("fa-line-chart", "teal", "Today's numbers, profit, late money and month-end"),
    "menu_ufi_settings": ("fa-cogs", "grey", "Accounts, ports, yards, fleet and lists"),
}

# Counts shown next to a menu (model, domain): work that is waiting, not totals.
COUNTS = {
    "menu_ufi_vehicles_board": ("ufi.vehicle", [("state", "!=", "closed")]),
    "menu_ufi_sales_complaints": ("ufi.complaint", [("stage", "in", ("new", "in_progress"))]),
    "menu_ufi_mytrips": ("ufi.trip", [("driver_id.user_id", "=", "uid"), ("state", "not in", ("done", "cancel"))]),
    "menu_ufi_transport_pickup": ("ufi.trip", [("trip_type", "=", "pickup"), ("state", "not in", ("done", "cancel"))]),
    "menu_ufi_transport_trips": ("ufi.trip", [("trip_type", "=", "truck"), ("state", "not in", ("done", "cancel"))]),
    "menu_ufi_transport_drayage": ("ufi.trip", [("trip_type", "=", "drayage"), ("state", "not in", ("done", "cancel"))]),
    "menu_ufi_yard_expected": ("ufi.yard.stay", [("state", "=", "expected")]),
    "menu_ufi_yard_parked": ("ufi.yard.stay", [("state", "=", "in")]),
    "menu_ufi_yard_inspections": ("ufi.inspection", [("result", "=", "pending")]),
    "menu_ufi_yard_repairs": ("ufi.repair", [("state", "in", ("draft", "in_progress"))]),
    "menu_ufi_yard_ready": ("ufi.vehicle", [("state", "in", ("in_yard", "ready")), ("booking_id", "=", False)]),
    "menu_ufi_shipping_bookings": ("ufi.booking", [("state", "not in", ("done", "cancel"))]),
    "menu_ufi_shipping_board": ("ufi.booking.container", [("stage", "in", ("to_collect", "in_yard", "ready", "at_port"))]),
    "menu_ufi_shipping_free": ("ufi.booking", [("state", "in", ("open", "vanning")), ("booking_type", "=", "container"),
                                              ("free_places", ">", 0)]),
    "menu_ufi_shipping_roro": ("ufi.booking", [("booking_type", "=", "roro"), ("state", "not in", ("done", "cancel"))]),
    "menu_ufi_billing_charges": ("ufi.charge", [("state", "=", "to_invoice")]),
    "menu_ufi_vanning": ("ufi.vanning", [("state", "in", ("waiting", "loading"))]),
    "menu_ufi_yard_containers": ("ufi.booking.container", [("empty_in_date", "!=", False), ("returned_date", "=", False),
                                                          ("booking_id.state", "not in", ("cancel", "done", "shipped"))]),
    "menu_ufi_billing_recycle": ("ufi.vehicle", [("recycle_refund_state", "in", ("to_claim", "claimed"))]),
}

# Short names for the counts, so a number is never a puzzle.
COUNT_HINT = {
    "ufi.vehicle": "cars", "ufi.complaint": "open", "ufi.trip": "open", "ufi.yard.stay": "cars",
    "ufi.inspection": "pending", "ufi.repair": "open", "ufi.booking": "open", "ufi.booking.container": "in Japan", "ufi.charge": "waiting",
    "ufi.vanning": "to load",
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
    (("sales", "operations", "yard"), "ufi.car.paste", "Paste a list of cars",
     "A customer's Excel list or a WhatsApp message: all cars at once.", "fa-clipboard",
     "ufi_shipping.action_ufi_car_paste"),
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
     "Reserve containers with a shipping line. Trucks and loading follow in Drayage and Vanning.", "fa-book",
     _new("ufi.booking", "New booking")),
    (("operations",), "ufi.trip", "Open the trip board",
     "Empties to collect and sealed containers to deliver, with combined trips suggested.", "fa-truck",
     "ufi_shipping.action_ufi_drayage_board"),
    (("yard",), "ufi.yard.stay", "See the yard today",
     "Cars and containers in the yard, their positions, inspections and repairs.", "fa-map-marker",
     "ufi_shipping.action_ufi_yard_board"),
    (("operations", "yard"), "ufi.vanning", "Load a container",
     "Containers in the yard waiting for cars. Load, then seal.", "fa-cube",
     "ufi_shipping.action_ufi_vanning"),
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
    (("vanned",), "Vanning", "Vanning", "Load parked cars into the container, seal it"),
    (("customs", "bl"), "Customs & B/L", "Shipping", "Export cancellation and bill of lading"),
    (("payment",), "Invoice & payment", "Accounts", "Invoice the booking, release each customer's B/L when paid"),
    (("transit",), "On the way", "Shipping", "Track the ETA, close on arrival"),
]


def _list(name, model, domain, views=("list", "kanban", "form"), context=None):
    return {"type": "ir.actions.act_window", "name": name, "res_model": model, "domain": domain,
            "views": [[False, v] for v in views], "context": context or {}}


class UfiHome(models.AbstractModel):
    _name = "ufi.home"
    _description = "UFI main menu"

    def _todo(self):
        """Work waiting today, in the order a car moves, for whatever this user may open."""
        env, out = self.env, []
        now = fields.Datetime.now()
        warn = env.company.ufi_vanning_check_days or 2

        def add(who, model, domain, text, hint, icon, action=None):
            # everyone sees the work of their own role; management and administrators see all of it
            if not any(env.user.has_group(f"ufi_shipping.group_ufi_{g}") for g in who + ("management",)) \
                    or not env[model].has_access("read"):
                return
            count = env[model].search_count(domain)
            if count:
                out.append({"key": text, "count": count, "text": text, "hint": hint, "icon": icon,
                            "action": action or _list(text, model, domain)})

        if env.user.has_group("ufi_shipping.group_ufi_driver"):
            add(("driver",), "ufi.trip", [("driver_id.user_id", "=", env.uid),
                                          ("state", "in", ("planned", "picked_up", "on_way"))],
                "Your trips to do", "Open a trip, then press Picked up and Delivered", "fa-truck",
                env["ir.actions.act_window"]._for_xml_id("ufi_shipping.action_ufi_trip_mine"))
        add(("operations",), "ufi.vehicle", [("state", "=", "new")], "New cars to collect",
            "Plan an auction pickup or truck trip", "fa-road")
        add(("yard",), "ufi.yard.stay", [("state", "=", "expected")], "Cars expected at the gate",
            "Check them in when they arrive", "fa-sign-in")
        add(("yard",), "ufi.vehicle", [("state", "=", "in_yard"), ("inspection_result", "=", "none"), ("inspection_needed", "=", True)], "Cars to inspect",
            "Record the inspection result", "fa-search")
        add(("yard", "operations"), "ufi.inspection", [("result", "=", "failed"), ("reinspection_ids", "=", False)],
            "Failed inspections to follow up", "Send to repair, then book the re-inspection", "fa-wrench")
        add(("operations",), "ufi.booking.container", [("process_stage", "=", "pickup")],
            "Empty containers to collect", "Plan the truck on the Drayage trip board", "fa-truck",
            env["ir.actions.server"]._for_xml_id("ufi_shipping.action_ufi_drayage_board"))
        add(("yard", "operations"), "ufi.booking.container", [("empty_in_date", "!=", False), ("returned_date", "=", False),
                                                            ("yard_position", "=", False),
                                                            ("booking_id.state", "not in", ("cancel", "done", "shipped"))],
            "Containers without a yard position", "Type where each container stands", "fa-map-marker",
            env["ir.actions.act_window"]._for_xml_id("ufi_shipping.action_ufi_containers_in_yard"))
        add(("operations", "yard"), "ufi.vanning", [("state", "in", ("waiting", "loading"))], "Containers to load",
            "Open the vanning, load parked cars and seal", "fa-cube",
            env["ir.actions.act_window"]._for_xml_id("ufi_shipping.action_ufi_vanning"))
        add(("operations",), "ufi.booking", [("state", "in", ("open", "vanning")), ("cutoff", "!=", False),
                            ("cutoff", "<=", now + timedelta(days=warn))], "Containers closing soon",
            "Load and seal in Vanning before the cut-off, or record the sailing with unused space", "fa-clock-o")
        add(("operations",), "ufi.booking", [("state", "in", ("open", "vanning", "closed")), ("hybrid_papers_sent", "=", False),
                            ("vehicle_ids.fuel_type", "in", ("hybrid", "electric"))], "Hybrid cars: declaration to send",
            "The shipping line needs an extra paper for hybrid and electric cars", "fa-bolt")
        add(("operations",), "ufi.booking.container", [("process_stage", "=", "sealed")],
            "Sealed containers to take to the port", "Plan the truck on the Drayage trip board", "fa-truck",
            env["ir.actions.server"]._for_xml_id("ufi_shipping.action_ufi_drayage_board"))
        add(("operations",), "ufi.booking", [("state", "in", ("closed", "shipped")), ("bl_issued", "=", False)], "Master B/L to record",
            "Type the shipping line's B/L number: each customer's own B/L is then made", "fa-file-text-o")
        add(("accounts",), "ufi.charge", [("state", "=", "to_invoice")], "Lines waiting to be invoiced",
            "Invoice a customer, or Invoice booking", "fa-pencil-square-o")
        if env["account.move"].has_access("read"):
            add(("accounts",), "account.move", [("move_type", "=", "out_invoice"), ("state", "=", "draft"),
                                 ("invoice_line_ids.ufi_charge_ids", "!=", False)],
                "Draft customer invoices", "Check and press Confirm", "fa-check-square-o",
                _list("Draft customer invoices", "account.move",
                      [("move_type", "=", "out_invoice"), ("state", "=", "draft"),
                       ("invoice_line_ids.ufi_charge_ids", "!=", False)], ("list", "form")))
        add(("accounts",), "ufi.inspection", [("result", "!=", "pending"), ("vendor_billed", "=", False), ("vendor_fee", ">", 0)],
            "Inspections not billed by the vendor yet", "Create vendor bill from work done", "fa-file-o")
        return out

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

        def leaves(menu, group=""):
            out = []
            for child in menu.child_id.sorted(lambda m: (m.sequence, m.id)):
                if child.id not in visible:
                    continue
                if child.action:
                    count = self._count(xmlid.get(child.id))
                    out.append({"id": child.id, "name": child.name, "group": group, "action_id": child.action.id,
                                "count": count, "hint": COUNT_HINT.get(COUNTS.get(xmlid.get(child.id), ("",))[0], "")})
                out += leaves(child, group if child.action else child.name)
            return out

        areas = []
        for area in Menu.browse(root.child_id.ids).sorted(lambda m: (m.sequence, m.id)):
            key = xmlid.get(area.id, "")
            if area.id not in visible or key == "menu_ufi_home":
                continue
            items = leaves(area)
            if area.action:  # a menu that opens its screen directly
                items.insert(0, {"id": area.id, "name": area.name, "group": "", "action_id": area.action.id,
                                 "count": self._count(key), "hint": COUNT_HINT.get(COUNTS.get(key, ("",))[0], "")})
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
        office = any(user.has_group(f"ufi_shipping.group_ufi_{g}") for g in UFI_GROUPS if g != "driver")
        if office and self.env["ufi.vehicle"].has_access("read"):  # a driver only needs their trips
            Vehicle = self.env["ufi.vehicle"]
            counts = dict(Vehicle._read_group([("state", "!=", "closed")], ["state"], ["__count"]))
            for n, (states, step, who, what) in enumerate(STEPS, 1):
                steps.append({"n": n, "label": step, "who": who, "what": what,
                              "count": sum(counts.get(st, 0) for st in states),
                              "action": {"type": "ir.actions.act_window", "name": f"Cars: {step}",
                                         "res_model": "ufi.vehicle", "domain": [("state", "in", states)],
                                         "views": [[False, "list"], [False, "kanban"], [False, "form"]]}})
        return {"user": self.env.user.name, "starts": starts, "steps": steps, "todo": self._todo(), "company": self.env.company.name, "areas": areas,
                "can_search_cars": office and self.env["ufi.vehicle"].has_access("read")}


UFI_GROUPS = ("sales", "operations", "driver", "yard", "accounts", "management", "admin")


class ResUsersUfiHome(models.Model):
    _inherit = "res.users"

    @api.model
    def _ufi_default_operator(self):
        """New users get the all-in-one Operator role (one person runs UFI)."""
        default = self.env.ref("base.default_user_group", raise_if_not_found=False)
        operator = self.env.ref("ufi_shipping.group_ufi_operator", raise_if_not_found=False)
        if default and operator and operator not in default.implied_ids:
            default.sudo().implied_ids = [(4, operator.id)]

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
