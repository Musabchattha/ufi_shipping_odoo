"""Screen helpers: counters for the smart buttons at the top of the forms, the colours used by the
kanban boards and the actions behind each button. No business rule lives here."""
from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError

# kanban colour index (Odoo palette) per trip type: truck = blue, pickup = green, drayage = orange
TRIP_COLORS = {"truck": 4, "pickup": 10, "drayage": 2}


def window(name, model, domain, context=None, views="list,form", res_id=None):
    action = {
        "type": "ir.actions.act_window", "name": name, "res_model": model,
        "view_mode": views, "domain": domain, "context": context or {},
    }
    if res_id:
        action.update(res_id=res_id, view_mode="form")
    return action


def count_by(env, model, field, ids, extra=None):
    """Count related records per id. Returns nothing for users who may not read that model."""
    if not ids or not env[model].has_access("read"):
        return {}
    data = env[model]._read_group([(field, "in", ids)] + (extra or []), [field], ["__count"])
    return {rec.id: count for rec, count in data}


class UfiVehicleUi(models.Model):
    _inherit = "ufi.vehicle"

    trip_count = fields.Integer(compute="_compute_ui_counts")
    yard_stay_count = fields.Integer(compute="_compute_ui_counts")
    inspection_count = fields.Integer(compute="_compute_ui_counts")
    repair_count = fields.Integer(compute="_compute_ui_counts")
    charge_count = fields.Integer(compute="_compute_ui_counts")
    invoice_count = fields.Integer(compute="_compute_ui_counts")
    complaint_count = fields.Integer(compute="_compute_ui_counts")
    journey_progress = fields.Integer(compute="_compute_journey_progress",
                                      help="How far along its journey the car is, in percent.")
    partner_avatar = fields.Binary(related="partner_id.avatar_128")
    next_step = fields.Char(compute="_compute_next_step")

    def _compute_next_step(self):
        steps = {
            "new": "Plan the auction pickup or a truck trip to bring the car to the yard.",
            "pickup": "Check the car in at the yard gate when it arrives.",
            "vanned": "Loaded. The booking's Master B/L step records the export papers.",
            "customs": "Customs and B/L are handled on the booking.",
            "bl": "The B/L is ready. It is released when the customer pays.",
            "payment": "Waiting for the customer's payment.",
            "transit": "The car is on its way. Press Close when it has arrived.",
        }
        follow = {"repair": "Inspection failed: press Send to repair, then Book re-inspection. ",
                  "repairing": "Repair in progress: when it is done, press Book re-inspection. ",
                  "reinspect": "Repair done: press Book re-inspection. ",
                  "booked": "Re-inspection booked: enter its result when done. "}
        for rec in self:
            prefix = follow.get(rec.inspection_follow_up, "") if rec.state in ("in_yard", "ready") else ""
            if rec.state == "in_yard" and rec.inspection_needed and rec.inspection_result == "none":
                prefix = "Record the inspection (Inspections button). "
            if rec.state == "in_yard":
                rec.next_step = ("When the export papers are ready, press Export papers ready (the car is then ready for vanning)."
                                 if not rec.export_papers_ready and rec.shipping_method == "container"
                                 else "Press Ready for vanning, then add the car to a booking.")
            elif rec.state == "ready":
                rec.next_step = ("Add the car to a booking (Purchases > Container bookings > Add cars)."
                                 if not rec.booking_id else f"On booking {rec.booking_id.display_name}: waits for loading.")
            else:
                rec.next_step = steps.get(rec.state, False)
            if prefix:
                rec.next_step = prefix + (rec.next_step or "")

    def _compute_ui_counts(self):
        ids = self.ids
        trips = count_by(self.env, "ufi.trip.line", "vehicle_id", ids)
        stays = count_by(self.env, "ufi.yard.stay", "vehicle_id", ids)
        insp = count_by(self.env, "ufi.inspection", "vehicle_id", ids)
        reps = count_by(self.env, "ufi.repair", "vehicle_id", ids)
        charges = count_by(self.env, "ufi.charge", "vehicle_id", ids, [("state", "=", "to_invoice")])
        compl = count_by(self.env, "ufi.complaint", "vehicle_id", ids)
        can_moves = self.env["account.move"].has_access("read") and self.env["ufi.charge"].has_access("read")
        for rec in self:
            rec.trip_count = trips.get(rec.id, 0)
            rec.yard_stay_count = stays.get(rec.id, 0)
            rec.inspection_count = insp.get(rec.id, 0)
            rec.repair_count = reps.get(rec.id, 0)
            rec.charge_count = charges.get(rec.id, 0)
            rec.complaint_count = compl.get(rec.id, 0)
            rec.invoice_count = len(rec._ui_invoices()) if can_moves else 0

    @api.depends("state")
    def _compute_journey_progress(self):
        from .vehicle import JOURNEY_ORDER
        last = len(JOURNEY_ORDER) - 1
        for rec in self:
            rec.journey_progress = round(JOURNEY_ORDER.index(rec.state) * 100 / last) if rec.state else 0

    def _ui_invoices(self):
        self.ensure_one()
        if not self.id:
            return self.env["account.move"]
        moves = self.charge_ids.invoice_id | self.move_line_ids.move_id
        return moves.filtered(lambda m: m.move_type in ("out_invoice", "out_refund"))

    def action_ui_trips(self):
        self.ensure_one()
        return window("Trips", "ufi.trip", [("line_ids.vehicle_id", "=", self.id)], views="list,kanban,form")

    def action_ui_yard_stays(self):
        self.ensure_one()
        return window("Yard stays", "ufi.yard.stay", [("vehicle_id", "=", self.id)],
                      {"default_vehicle_id": self.id})

    def action_ui_inspections(self):
        self.ensure_one()
        return window("Inspections", "ufi.inspection", [("vehicle_id", "=", self.id)],
                      {"default_vehicle_id": self.id})

    def action_ui_repairs(self):
        self.ensure_one()
        return window("Repair jobs", "ufi.repair", [("vehicle_id", "=", self.id)],
                      {"default_vehicle_id": self.id}, views="list,kanban,form")

    def action_ui_charges(self):
        self.ensure_one()
        return window("Lines to invoice", "ufi.charge", [("vehicle_id", "=", self.id)],
                      {"default_vehicle_id": self.id, "default_partner_id": self.partner_id.id,
                       "search_default_to_invoice": 1})

    def action_ui_invoices(self):
        self.ensure_one()
        return window("Invoices", "account.move", [("id", "in", self._ui_invoices().ids)],
                      {"default_move_type": "out_invoice"})

    def action_ui_complaints(self):
        self.ensure_one()
        return window("Complaints", "ufi.complaint", [("vehicle_id", "=", self.id)],
                      {"default_vehicle_id": self.id, "default_partner_id": self.partner_id.id},
                      views="list,kanban,form")


class UfiBookingUi(models.Model):
    _inherit = "ufi.booking"

    state = fields.Selection(group_expand="_ui_expand_states")
    space_status = fields.Selection(
        [("full", "Full"), ("filling", "Filling"), ("empty", "No cars yet"), ("na", "RoRo")],
        compute="_compute_space_status", store=True, string="Space")
    fill_percent = fields.Integer("Filled (%)", compute="_compute_space_status", store=True)
    customer_count = fields.Integer(compute="_compute_ui_counts")
    charge_count = fields.Integer(compute="_compute_ui_counts")
    invoice_count = fields.Integer(compute="_compute_ui_counts")
    bill_count = fields.Integer(compute="_compute_ui_counts")
    drayage_count = fields.Integer(compute="_compute_ui_counts")
    cutoff_status = fields.Selection(
        [("none", "No cut-off"), ("passed", "Cut-off passed"), ("soon", "Cut-off soon"), ("ok", "On time")],
        compute="_compute_cutoff_status")
    bl_unpaid = fields.Boolean("B/L held (unpaid)", compute="_compute_cutoff_status",
                               help="A B/L number exists but the B/L is not released yet.")
    next_step = fields.Char(compute="_compute_next_step")
    space_summary = fields.Char(compute="_compute_space_html")
    space_html = fields.Html(compute="_compute_space_html", sanitize=False)
    cost_per_place = fields.Monetary(compute="_compute_cost_panel", currency_field="currency_id",
                                     help="Expected carrier cost divided by the maximum number of cars.")
    unfilled_cost = fields.Monetary("Cost of free places", compute="_compute_cost_panel",
                                    currency_field="currency_id",
                                    help="Carrier cost not recovered if the free places stay empty at sailing.")
    to_invoice_amount = fields.Monetary("Waiting to be invoiced", compute="_compute_cost_panel",
                                        currency_field="currency_id")

    def _compute_next_step(self):
        for rec in self:
            if rec.state == "draft":
                step = "Type the carrier booking number and save: the booking is then confirmed."
            elif rec.state in ("open", "vanning") and not rec.vehicle_ids:
                step = "Press Add cars to put cars from the yard on this booking."
            elif rec.state in ("open", "vanning") and rec.booking_type == "container":
                step = "Scan each car as it goes in, type the container and seal numbers, then Close container."
            elif rec.state == "open":
                step = "Type each terminal receipt, then press Cars at terminal."
            elif rec.state in ("closed", "shipped"):
                drafts = self.env["ufi.charge"].search_count([
                    "|", ("booking_id", "=", rec.id), ("vehicle_id", "in", rec.vehicle_ids.ids),
                    ("invoice_id.state", "=", "draft")]) if self.env["ufi.charge"].has_access("read") and rec.id else 0
                if not rec.bl_issued:
                    step = "When customs has cleared the papers, type the master B/L number and press Master B/L received."
                elif rec.state == "closed":
                    step = "Press Sailed when the vessel leaves."
                elif rec.to_invoice_amount or drafts:
                    step = "Press Invoice customers: one confirmed invoice per customer."
                elif not rec.bl_released:
                    step = "When a customer has paid, press Release paid B/Ls. The others stay held."
                else:
                    step = "Everything is billed and every customer's B/L is released. Press Close booking when the cars have arrived."
            else:
                step = False
            rec.next_step = step

    @api.depends("car_count", "loaded_count", "max_cars", "booking_type", "vehicle_ids.loaded",
                 "vehicle_ids.container_id", "container_ids.max_cars", "container_ids.container_number")
    def _compute_space_html(self):
        for rec in self:
            if rec.booking_type != "container" or not rec.max_cars:
                rec.space_html = rec.space_summary = False
                continue
            summary = (f"{rec.container_count} containers: " if rec.container_count > 1 else "") \
                + f"{rec.car_count} of {rec.max_cars} places used, {rec.loaded_count} loaded, "
            summary += f"{rec.free_places} free." if rec.free_places else "full."
            if rec.cutoff and rec.state in ("draft", "open", "vanning"):
                days = rec.days_to_cutoff
                summary += " Cut-off passed." if days < 0 else (" Cut-off today." if days == 0 else f" Cut-off in {days} day(s).")
            rec.space_summary = summary
            cars = rec.vehicle_ids.sorted(lambda v: (not v.loaded, v.loading_sequence, v.id))
            groups = []  # (label, places, cars) per container; cars not in a container yet fill free places
            waiting = list(cars.filtered(lambda v: not v.container_id))
            boxes_list = rec.container_ids if "container_ids" in rec._fields else []
            if boxes_list:
                for box in boxes_list:
                    inside = list(cars.filtered(lambda v, b=box: v.container_id == b))
                    while waiting and len(inside) < box.max_cars:
                        inside.append(waiting.pop(0))
                    groups.append((box.name, box.max_cars, inside))
            else:
                groups.append((False, rec.max_cars, waiting))
            rows = []
            for label, places, inside in groups:
                boxes = []
                for i in range(places):
                    car = inside[i] if i < len(inside) else None
                    if car:
                        css = "o_ufi_slot o_ufi_slot_loaded" if car.loaded else "o_ufi_slot o_ufi_slot_taken"
                        if car.inspection_failed:
                            css += " o_ufi_slot_flag"
                        title = f"{car.chassis_number} - {car.partner_id.name or ''}"
                        text = (car.model_id.name or car.chassis_number or "")[:10]
                        boxes.append(Markup('<span class="%s" title="%s">%s</span>') % (css, title, text))
                    else:
                        boxes.append(Markup('<span class="o_ufi_slot o_ufi_slot_free" title="Free place">free</span>'))
                head = Markup('<div class="o_ufi_slots_label">%s</div>') % label if len(groups) > 1 else ""
                rows.append(head + Markup('<div class="o_ufi_slots">%s</div>') % Markup("").join(boxes))
            rec.space_html = Markup("").join(rows)

    def _compute_cost_panel(self):
        can = self.env["ufi.charge"].has_access("read")
        for rec in self:
            rec.cost_per_place = rec.carrier_cost / rec.max_cars if rec.max_cars else 0.0
            rec.unfilled_cost = rec.cost_per_place * rec.free_places if rec.booking_type == "container" else 0.0
            rec.to_invoice_amount = sum(rec._ui_waiting_charges().mapped("amount")) if can and rec.id else 0.0

    def _ui_waiting_charges(self):
        self.ensure_one()
        return self.env["ufi.charge"].search([
            ("state", "=", "to_invoice"),
            "|", ("booking_id", "=", self.id), ("vehicle_id", "in", self.vehicle_ids.ids)])

    def action_ui_add_cars(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window", "name": f"Add cars to {self.name}", "res_model": "ufi.booking.add.cars",
            "view_mode": "form", "target": "new",
            "context": {"default_booking_id": self.id, "dialog_size": "extra-large"},
        }

    def action_ui_invoice(self):
        """One draft invoice per customer with every waiting line of the booking and its cars (P1.4)."""
        self.ensure_one()
        charges = self._ui_waiting_charges()
        if not charges:
            raise UserError("Nothing is waiting to be invoiced for this booking.")
        return charges.action_create_invoices()

    @api.model
    def _ui_expand_states(self, states, domain):
        """Show the booking columns in flow order, also when empty (not Cancelled)."""
        return ["draft", "open", "vanning", "closed", "shipped", "done"]

    @api.depends("car_count", "max_cars", "booking_type")
    def _compute_space_status(self):
        for rec in self:
            if rec.booking_type != "container":
                rec.space_status, rec.fill_percent = "na", 0
                continue
            rec.fill_percent = round(rec.car_count * 100 / rec.max_cars) if rec.max_cars else 0
            if not rec.car_count:
                rec.space_status = "empty"
            elif rec.car_count >= rec.max_cars:
                rec.space_status = "full"
            else:
                rec.space_status = "filling"

    def _compute_cutoff_status(self):
        warn = self.env.company.ufi_vanning_check_days or 2
        for rec in self:
            rec.bl_unpaid = bool(rec.bl_number) and not rec.bl_released
            if not rec.cutoff or rec.state not in ("draft", "open", "vanning"):
                rec.cutoff_status = "none"
            elif rec.days_to_cutoff < 0:
                rec.cutoff_status = "passed"
            elif rec.days_to_cutoff <= warn:
                rec.cutoff_status = "soon"
            else:
                rec.cutoff_status = "ok"

    def _compute_ui_counts(self):
        charges = count_by(self.env, "ufi.charge", "booking_id", self.ids, [("state", "=", "to_invoice")])
        can_moves = self.env["account.move"].has_access("read") and self.env["ufi.charge"].has_access("read")
        customers = count_by(self.env, "ufi.booking.customer", "booking_id", self.ids)
        for rec in self:
            rec.customer_count = customers.get(rec.id, 0)
            rec.charge_count = charges.get(rec.id, 0)
            rec.drayage_count = len(rec.drayage_trip_ids)
            moves = rec._ui_moves() if can_moves else self.env["account.move"]
            rec.invoice_count = len(moves.filtered(lambda m: m.move_type in ("out_invoice", "out_refund")))
            rec.bill_count = len(moves.filtered(lambda m: m.move_type in ("in_invoice", "in_refund")))

    def _ui_moves(self):
        self.ensure_one()
        if not self.id:
            return self.env["account.move"]
        # Invoice booking also bills the cars' own lines (parking, inspection...): count those invoices too
        car_charges = self.env["ufi.charge"].sudo().search(
            [("vehicle_id", "in", self.vehicle_ids.ids), ("invoice_id", "!=", False)]) if self.vehicle_ids else []
        moves = self.charge_ids.invoice_id | self.move_line_ids.move_id
        return moves | car_charges.invoice_id.with_env(self.env) if car_charges else moves

    def action_ui_cars(self):
        self.ensure_one()
        return window(f"Cars on {self.name}", "ufi.vehicle", [("booking_id", "=", self.id)],
                      {"default_booking_id": self.id}, views="list,kanban,form")

    def action_ui_charges(self):
        self.ensure_one()
        return window("Lines to invoice", "ufi.charge", [("booking_id", "=", self.id)],
                      {"default_booking_id": self.id, "search_default_to_invoice": 1})

    def action_ui_invoices(self):
        self.ensure_one()
        moves = self._ui_moves().filtered(lambda m: m.move_type in ("out_invoice", "out_refund"))
        return window("Customer invoices", "account.move", [("id", "in", moves.ids)],
                      {"default_move_type": "out_invoice"})

    def action_ui_bills(self):
        self.ensure_one()
        moves = self._ui_moves().filtered(lambda m: m.move_type in ("in_invoice", "in_refund"))
        return window("Vendor bills", "account.move", [("id", "in", moves.ids)],
                      {"default_move_type": "in_invoice"})

    def action_ui_drayage(self):
        self.ensure_one()
        return window("Drayage", "ufi.trip", [("id", "in", self.drayage_trip_ids.ids)],
                      {"default_booking_id": self.id, "default_trip_type": "drayage"})


class UfiTripUi(models.Model):
    _inherit = "ufi.trip"

    state = fields.Selection(group_expand="_ui_expand_states")
    next_step = fields.Char(compute="_compute_next_step")

    def _compute_next_step(self):
        for rec in self:
            if rec.state == "draft" and rec.trip_type == "drayage" and rec.drayage_pattern != "combined" \
                    and rec.leg_ids.filtered(lambda l: l.leg_type == "1_empty" and l.state == "done"):
                step = ("The empty container is in the yard. Load the cars and close the container, then choose who "
                        "takes it to the port. The trip finishes when the loaded container is at the port.")
            elif rec.state == "draft":
                if not rec.line_ids and rec.trip_type != "drayage":
                    step = "Add the cars to move in the Cars tab, then choose the driver (or a vendor)."
                elif not rec.driver_id and not rec.vendor_id:
                    step = "Choose the driver and truck, or a transport vendor, then press Plan."
                else:
                    step = "Press Plan. The driver will see the trip in My trips."
            elif rec.trip_type == "drayage" and rec.state in ("planned", "picked_up", "on_way"):
                if rec.drayage_pattern == "combined":
                    step = ("Press Picked up when the truck leaves with the loaded container. When the empty "
                            "container is at the yard, press Delivered: both bookings are updated.")
                else:
                    step = ("Press Done on the empty container line when it is at the yard. After loading the cars "
                            "and closing the container, press Delivered when it is at the port.")
            else:
                step = {
                    "planned": "When the driver has the cars, press Picked up.",
                    "picked_up": "Press On the way when the truck leaves, or Delivered when it arrives.",
                    "on_way": "When the cars arrive, press Delivered. Cars going to the yard then wait for gate check-in.",
                    "delivered": "Add any trip costs (fuel, tolls), then press Done to create the lines to invoice.",
                }.get(rec.state, False)
            rec.next_step = step

    @api.model
    def _ui_expand_states(self, states, domain):
        return ["draft", "planned", "picked_up", "on_way", "delivered", "done"]

    type_color = fields.Integer(compute="_compute_type_color")
    is_late = fields.Boolean(compute="_compute_type_color", help="Still open after its planned end.")

    def _compute_type_color(self):
        now = fields.Datetime.now()
        for rec in self:
            rec.type_color = TRIP_COLORS.get(rec.trip_type, 0)
            end = rec.date_end
            if rec.trip_type == "drayage" and rec.drayage_pattern != "combined" \
                    and rec.leg_ids.filtered(lambda l: l.leg_type == "1_empty" and l.state == "done"):
                end = rec.sudo().booking_id.cutoff  # the empty is in; the loaded container must make the cut-off
            rec.is_late = rec.state in ("planned", "picked_up", "on_way") and bool(end) and end < now


class UfiYardStayUi(models.Model):
    _inherit = "ufi.yard.stay"

    next_step = fields.Char(compute="_compute_next_step")

    def _compute_next_step(self):
        for rec in self:
            rec.next_step = {
                "expected": "When the car is at the gate, press Check in and give it a parking place.",
                "in": "Record the inspection from the car. Press Check out when the car leaves for vanning or delivery.",
            }.get(rec.state, False)

    over_free_days = fields.Boolean(compute="_compute_over_free_days")
    make_model = fields.Char(compute="_compute_over_free_days")

    def _compute_over_free_days(self):
        for rec in self:
            rec.over_free_days = rec.state == "in" and rec.chargeable_days > 0
            car = rec.vehicle_id
            rec.make_model = " ".join(filter(None, [car.make_id.name, car.model_id.name])) if car else False


class ResPartnerUi(models.Model):
    _inherit = "res.partner"

    ufi_booking_count = fields.Integer(compute="_compute_ufi_ui_counts")
    ufi_charge_count = fields.Integer(compute="_compute_ufi_ui_counts")
    ufi_complaint_count = fields.Integer(compute="_compute_ufi_ui_counts")

    def _compute_ufi_ui_counts(self):
        env = self.env
        bookings = count_by(env, "ufi.booking.customer", "partner_id", self.ids)
        charges = count_by(env, "ufi.charge", "partner_id", self.ids, [("state", "=", "to_invoice")])
        compl = count_by(env, "ufi.complaint", "partner_id", self.ids)
        for rec in self:
            rec.ufi_booking_count = bookings.get(rec.id, 0)
            rec.ufi_charge_count = charges.get(rec.id, 0)
            rec.ufi_complaint_count = compl.get(rec.id, 0)

    def action_ufi_open_bookings(self):
        self.ensure_one()
        return window("Bookings", "ufi.booking", [("customer_line_ids.partner_id", "=", self.id)],
                      views="kanban,list,form")

    def action_ufi_open_charges(self):
        self.ensure_one()
        return window("Lines to invoice", "ufi.charge", [("partner_id", "=", self.id)],
                      {"default_partner_id": self.id, "search_default_to_invoice": 1})

    def action_ufi_open_complaints(self):
        self.ensure_one()
        return window("Complaints", "ufi.complaint", [("partner_id", "=", self.id)],
                      {"default_partner_id": self.id}, views="list,kanban,form")
