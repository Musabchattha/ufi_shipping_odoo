from datetime import timedelta

from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

PAID_STATES = ("paid", "in_payment", "reversed")


class UfiBooking(models.Model):
    """One booking with the shipping line. Usually made ahead, before any customer or car (P2.5).
    It holds the price, the cars, the customers, papers, bills and profit."""
    _name = "ufi.booking"
    _description = "Container / RoRo booking"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "cutoff, id desc"
    _rec_names_search = ["carrier_reference", "name"]

    name = fields.Char("UFI reference", readonly=True, copy=False, default="New",
                       help="Our own number, used until the shipping line gives its booking number.")
    booking_type = fields.Selection([("container", "Container"), ("roro", "RoRo")], default="container",
                                    required=True, tracking=True)
    state = fields.Selection(
        [("draft", "Draft"), ("open", "Confirmed"), ("vanning", "Vanning"), ("closed", "Loaded"),
         ("shipped", "Sailed"), ("done", "Closed"), ("cancel", "Cancelled")],
        default="draft", required=True, tracking=True, index=True)
    carrier_id = fields.Many2one("res.partner", "Shipping line", required=True, tracking=True,
                                 domain=[("ufi_is_carrier", "=", True)])
    carrier_reference = fields.Char("Booking number", tracking=True, copy=False,
                                    help="The booking number given by the shipping line. The booking is shown and "
                                         "picked by this number everywhere; until it is known, the UFI reference is used.")
    vessel_id = fields.Many2one("ufi.vessel", "Vessel", tracking=True)
    voyage = fields.Char(tracking=True)
    pol_id = fields.Many2one("ufi.port", "Port of loading")
    pod_id = fields.Many2one("ufi.port", "Destination port", required=True, tracking=True)
    etd = fields.Date("ETD", tracking=True)
    eta = fields.Date("ETA", tracking=True)
    cutoff = fields.Datetime("Cut-off", tracking=True)
    depot = fields.Char("Empty depot")
    container_size = fields.Selection([("20", "20ft"), ("40", "40ft"), ("40hc", "40ft HC")], default="40")
    container_number = fields.Char(tracking=True)
    seal_number = fields.Char(tracking=True)
    release_number = fields.Char("Empty release number")
    max_cars = fields.Integer("Maximum cars", default=7, tracking=True,
                              help="1 to 7. Depends on car sizes; change per booking.")

    customer_line_ids = fields.One2many("ufi.booking.customer", "booking_id", "Customers")
    vehicle_ids = fields.One2many("ufi.vehicle", "booking_id", "Cars")
    car_count = fields.Integer(compute="_compute_places", store=True)
    loaded_count = fields.Integer(compute="_compute_places", store=True)
    free_places = fields.Integer(compute="_compute_places", store=True)
    days_to_cutoff = fields.Integer(compute="_compute_days_to_cutoff")
    failed_inspection_count = fields.Integer(compute="_compute_places", store=True)

    carrier_cost = fields.Monetary("Expected carrier cost", currency_field="currency_id", tracking=True)
    suggested_price = fields.Monetary("Suggested price (rate sheet)", currency_field="currency_id")
    expected_revenue = fields.Monetary(compute="_compute_expected", currency_field="currency_id")
    expected_margin = fields.Monetary(compute="_compute_expected", currency_field="currency_id")
    revenue = fields.Monetary(compute="_compute_profit", currency_field="currency_id")
    cost = fields.Monetary(compute="_compute_profit", currency_field="currency_id")
    profit = fields.Monetary(compute="_compute_profit", currency_field="currency_id")
    wip_balance = fields.Monetary("Held in WIP", compute="_compute_wip", currency_field="currency_id")
    wip_per_place = fields.Monetary(currency_field="currency_id", readonly=True, copy=False)
    wip_move_ids = fields.Many2many("account.move", string="WIP entries", readonly=True, copy=False)

    # free days and demurrage (P1.8)
    line_free_days = fields.Integer("Free days from line")
    customer_free_days = fields.Integer("Free days to customer")
    demurrage_rate = fields.Monetary("Demurrage per day", currency_field="currency_id")
    container_out_date = fields.Date("Empty picked up on")
    container_return_date = fields.Date("Returned to port on")
    container_days = fields.Integer("Days used", compute="_compute_demurrage")
    free_days_left = fields.Integer(compute="_compute_demurrage")
    demurrage_charged = fields.Boolean(readonly=True, copy=False)

    # papers
    export_papers_done = fields.Boolean("Export cancellation papers done", tracking=True)
    customs_reference = fields.Char("Customs declaration number")
    bl_number = fields.Char("Master B/L number", tracking=True)
    bl_released = fields.Boolean("All customer B/Ls released", readonly=True, tracking=True, copy=False)
    bl_release_approved_by = fields.Many2one("res.users", "Early release approved by", readonly=True, copy=False)
    notify_customers = fields.Boolean("Email customers on changes", default=True)

    drayage_main_trip_ids = fields.One2many("ufi.trip", "booking_id", "Own drayage trips")
    drayage_leg_ids = fields.One2many("ufi.trip.leg", "booking_id", "Container moves")
    drayage_trip_ids = fields.Many2many("ufi.trip", string="Drayage", compute="_compute_drayage_trips",
                                        compute_sudo=True,
                                        help="Also the combined trips that bring this booking its empty container.")
    charge_ids = fields.One2many("ufi.charge", "booking_id", "Lines to invoice")
    move_line_ids = fields.One2many("account.move.line", "ufi_booking_id", "Invoice and bill lines")
    company_id = fields.Many2one("res.company", default=lambda self: self.env.company, required=True)
    currency_id = fields.Many2one(related="company_id.currency_id")

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("name", "New") == "New":
                vals["name"] = self.env["ir.sequence"].next_by_code("ufi.booking") or "New"
            if vals.get("booking_type") == "roro":
                vals["container_count"] = 0
        return super().create(vals_list)

    def write(self, vals):
        old_eta = {rec.id: rec.eta for rec in self}
        old_etd = {rec.id: rec.etd for rec in self}
        res = super().write(vals)
        if "eta" in vals or "etd" in vals:
            for rec in self:
                if rec.eta != old_eta[rec.id] or rec.etd != old_etd[rec.id]:
                    rec._notify_customers(f"New dates for booking {rec.name}: ETD {rec.etd or '-'}, ETA {rec.eta or '-'}.")
        return res

    # ------------------------------------------------------------------
    @api.depends("vehicle_ids", "vehicle_ids.loaded", "vehicle_ids.inspection_failed", "max_cars", "booking_type")
    def _compute_places(self):
        for rec in self:
            rec.car_count = len(rec.vehicle_ids)
            rec.loaded_count = len(rec.vehicle_ids.filtered("loaded"))
            rec.failed_inspection_count = len(rec.vehicle_ids.filtered("inspection_failed"))
            rec.free_places = max(rec.max_cars - rec.car_count, 0) if rec.booking_type == "container" else 0

    def _compute_days_to_cutoff(self):
        now = fields.Datetime.now()
        for rec in self:
            rec.days_to_cutoff = (rec.cutoff.date() - now.date()).days if rec.cutoff else 0

    @api.depends("customer_line_ids.freight_price", "customer_line_ids.vanning_price", "customer_line_ids.mode",
                 "customer_line_ids.car_count", "carrier_cost")
    def _compute_expected(self):
        for rec in self:
            total = 0.0
            for line in rec.customer_line_ids:
                cars = max(line.car_count, 1)
                if line.mode == "whole":
                    total += line.freight_price + line.vanning_price
                else:
                    total += (line.freight_price + line.vanning_price) * cars
            rec.expected_revenue = total
            rec.expected_margin = total - rec.carrier_cost

    def _compute_profit(self):
        data = {}
        if self.ids:
            for bkg, rev, cost in self.env["ufi.profit.report"]._read_group(
                    [("booking_id", "in", self.ids)], ["booking_id"], ["revenue:sum", "cost:sum"]):
                data[bkg.id] = (rev, cost)
        for rec in self:
            rec.revenue, rec.cost = data.get(rec.id, (0.0, 0.0))
            rec.profit = rec.revenue - rec.cost

    def _compute_wip(self):
        for rec in self:
            account = rec.company_id.ufi_wip_account_id
            if not account or not rec.id:
                rec.wip_balance = 0.0
                continue
            lines = self.env["account.move.line"].sudo().search([
                ("ufi_booking_id", "=", rec.id), ("account_id", "=", account.id), ("parent_state", "=", "posted")])
            rec.wip_balance = sum(lines.mapped("balance"))

    @api.depends("container_out_date", "container_return_date", "customer_free_days",
                 "container_ids.empty_in_date", "container_ids.returned_date")
    def _compute_demurrage(self):
        today = fields.Date.context_today(self)
        for rec in self:
            if len(rec.container_ids) > 1:  # the container that is out longest
                rec.container_days = max(rec.container_ids.mapped("days_used"))
            elif rec.container_out_date:
                end = rec.container_return_date or today
                rec.container_days = max((end - rec.container_out_date).days, 0)
            else:
                rec.container_days = 0
            rec.free_days_left = rec.customer_free_days - rec.container_days

    # ------------------------------------------------------------------
    @api.constrains("max_cars", "booking_type")
    def _check_max_cars(self):
        for rec in self:
            if rec.booking_type == "container" and not 1 <= rec.max_cars <= 7:
                raise ValidationError("A container holds 1 to 7 cars.")

    @api.constrains("vehicle_ids", "max_cars")
    def _check_vehicles(self):
        for rec in self:
            if rec.booking_type == "container" and len(rec.vehicle_ids) > rec.max_cars:
                raise ValidationError(
                    f"Booking {rec.name} holds at most {rec.max_cars} cars. "
                    "Remove a car or raise the maximum on the booking.")
            customers = rec.customer_line_ids.partner_id
            # a car loaded by Vanning may wait for its price: Invoice and B/L lists its customer (1.14)
            for car in rec.vehicle_ids.filtered(lambda v: not v.loaded):
                if car.partner_id not in customers:
                    raise ValidationError(
                        f"Car {car.chassis_number}: add its customer {car.partner_id.name} to the booking first.")

    @api.onchange("carrier_id", "pod_id", "container_size", "booking_type", "etd")
    def _onchange_rate(self):
        if self.carrier_id and self.pod_id:
            size = "roro" if self.booking_type == "roro" else self.container_size
            rate = self.env["ufi.rate.sheet"].find_rate(self.carrier_id, self.pod_id, size, self.etd)
            if rate:
                self.carrier_cost = rate.cost
                self.suggested_price = rate.price

    # ------------------------------------------------------------------
    # Flow
    # ------------------------------------------------------------------
    def action_confirm(self):
        for rec in self:
            if not rec.carrier_reference:
                raise UserError("Type the carrier booking number first.")
            rec.state = "open"

    def action_propose_cars(self):
        """Fill free places with ready cars of the booking's customers for the same port, oldest first."""
        for rec in self:
            if rec.state not in ("open", "vanning"):
                raise UserError("Cars can only be proposed while the booking is filling.")
            customers = rec.customer_line_ids.partner_id
            if not customers:
                raise UserError("Add a customer first (whole container or per car).")
            cars = self.env["ufi.vehicle"].search([
                ("partner_id", "in", customers.ids), ("booking_id", "=", False),
                ("state", "in", ("in_yard", "ready")), ("shipping_method", "=", rec.booking_type),
                "|", ("destination_port_id", "=", rec.pod_id.id), ("destination_port_id", "=", False),
            ], order="checkin_date asc, id asc")
            places = rec.free_places if rec.booking_type == "container" else len(cars)
            cars[:places].write({"booking_id": rec.id})

    def action_start_vanning(self):
        for rec in self:
            if not rec.vehicle_ids:
                raise UserError("Add cars before vanning.")
            rec.state = "vanning"

    @api.depends("drayage_main_trip_ids", "drayage_leg_ids.trip_id")
    def _compute_drayage_trips(self):
        for rec in self:
            rec.drayage_trip_ids = rec.drayage_main_trip_ids | rec.drayage_leg_ids.trip_id

    def _drayage_legs(self, leg_type):
        """This booking's own container moves of one kind, on trips that are not cancelled."""
        self.ensure_one()
        return self.drayage_leg_ids.filtered(lambda l: l.leg_type == leg_type and l.trip_id.state != "cancel")

    def _drayage_leg_vals(self, leg_type, container=None):
        self.ensure_one()
        container = container or self.env["ufi.booking.container"]
        vals = {"leg_type": leg_type, "container_id": container.id, "container_number": container.container_number}
        if leg_type == "1_empty":
            vals.update(from_location=self.depot, to_location="Yard", release_number=self.release_number)
        else:
            vals.update(from_location="Yard", to_location=self.pol_id.name or "Port")
        return vals

    def _create_drayage_trip(self, leg_types, container=None):
        self.ensure_one()
        now = fields.Datetime.now()
        container = container or self._next_container(leg_types[0])
        return self.env["ufi.trip"].create({
            "trip_type": "drayage", "booking_id": self.id,
            "date_start": now, "date_end": now + timedelta(hours=4),
            "customer_charge": self.env["ufi.charge"]._usual_price("drayage") if "2_loaded" in leg_types else 0,
            "leg_ids": [(0, 0, dict(self._drayage_leg_vals(leg_type, container), sequence=10 * i))
                        for i, leg_type in enumerate(leg_types, 1)],
        })

    def action_create_drayage(self):
        """Open the booking's drayage trip, or make one with the moves that are still to do."""
        self.ensure_one()
        if self.booking_type != "container":
            raise UserError("RoRo has no drayage.")
        if self.container_count > 1:  # one truck per container
            for box in self.container_ids.filtered(lambda c: not c.empty_in_date and not c._drayage_legs("1_empty")):
                self._create_drayage_trip(["1_empty", "2_loaded"], box)
            return self.action_ui_drayage()
        trips = self.drayage_trip_ids.filtered(lambda t: t.state != "cancel")
        trip = (trips.filtered(lambda t: t.state != "done") or trips)[:1]
        if not trip:
            trip = self._create_drayage_trip(["2_loaded"] if self.container_out_date else ["1_empty", "2_loaded"])
        return {"type": "ir.actions.act_window", "res_model": "ufi.trip", "res_id": trip.id, "view_mode": "form"}

    def action_plan_combined_drayage(self):
        """New trip: this loaded container goes to the port and the truck brings an empty one back."""
        self.ensure_one()
        planned = self._drayage_legs("2_loaded").filtered(lambda l: l.state != "done")
        combined = planned.trip_id.filtered(lambda t: t.drayage_pattern == "combined")[:1]
        action = {"type": "ir.actions.act_window", "res_model": "ufi.trip", "view_mode": "form",
                  "views": [[False, "form"]], "name": "Take to port, bring an empty back"}
        if combined and not self._next_container("2_loaded", planned=True).filtered(
                lambda c: c not in planned.filtered(lambda l: l.trip_id.drayage_pattern == "combined").container_id):
            return dict(action, res_id=combined.id)
        return dict(action, context={"default_trip_type": "drayage", "default_drayage_pattern": "combined",
                                     "default_booking_id": self.id})

    def action_scan(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window", "name": f"Scan cars into {self.name}", "res_model": "ufi.vanning.scan",
            "view_mode": "form",
            "target": "new", "context": {"default_booking_id": self.id},
        }

    def action_close_vanning(self):
        for rec in self:
            if rec.state not in ("open", "vanning"):
                raise UserError("This booking is not being loaded.")
            missing = rec.vehicle_ids.filtered(lambda v: not v.loaded)
            if missing and rec.booking_type == "container":
                raise UserError("These cars are on the plan but were not scanned: "
                                + ", ".join(missing.mapped("chassis_number"))
                                + ". Scan them, or remove them from the booking (they wait for the next container).")
            if rec.booking_type == "container" and (not rec.container_number or not rec.seal_number):
                raise UserError("Type the container number and seal number before closing.")
            if rec.booking_type == "roro":
                no_receipt = rec.vehicle_ids.filtered(lambda v: not v.terminal_receipt)
                if no_receipt:
                    raise UserError("Record the terminal receipt for: " + ", ".join(no_receipt.mapped("chassis_number")))
                rec.vehicle_ids.write({"loaded": True})
            for car in rec.vehicle_ids:
                car.current_stay_id.action_check_out()
            rec.vehicle_ids._advance_to("vanned")
            rec._create_shipping_charges()
            rec._release_wip()
            if rec.booking_type == "container":
                for box in rec.container_ids.filtered("loaded_count"):
                    planned, trip = box._drayage_legs("2_loaded"), box._own_trip()
                    if trip and not planned:
                        trip.leg_ids = [(0, 0, dict(rec._drayage_leg_vals("2_loaded", box), sequence=20))]
                    planned.filtered(lambda l: l.state != "done" and not l.container_number).write(
                        {"container_number": box.container_number})
            rec.state = "closed"
            # combined trips that brought this container: its cars are known now, so charge them
            for trip in rec.drayage_leg_ids.trip_id.filtered(
                    lambda t: t.state == "done" and t.drayage_pattern == "combined" and t.empty_booking_id == rec):
                trip._charge_drayage(rec, trip.empty_customer_charge, "1_empty")
            where = f" (container {rec.container_number})" if rec.container_number else ""
            what = "handed in at the RoRo terminal for" if rec.booking_type == "roro" else "loaded on"
            rec._notify_customers(f"Your cars were {what} booking {rec.name}{where}.")

    bl_issued = fields.Boolean("Master B/L received", copy=False, tracking=True)

    def action_export_done(self):
        self.write({"export_papers_done": True})
        self.vehicle_ids.filtered("loaded").write({"export_cancel_done": True})
        self._sync_vehicle_states()

    def action_issue_bl(self):
        for rec in self:
            if not rec.bl_number:
                raise UserError("Type the B/L number in the Customs and B/L tab first, then press Master B/L received again.")
            rec.bl_issued = True
            rec._sync_vehicle_states()
            rec._notify_customers(f"B/L {rec.bl_number} is ready for booking {rec.name}.")

    def _customer_invoices(self):
        self.ensure_one()
        moves = self.sudo().charge_ids.invoice_id | self.sudo().move_line_ids.move_id
        return moves.filtered(lambda m: m.move_type == "out_invoice" and m.state == "posted")

    def action_release_bl(self):
        """The B/L is released only after the customer has paid, unless a manager approves (P2.9)."""
        # the one-person operator may release early too: the button asks first and the name is recorded
        is_manager = self.env.user.has_group("ufi_shipping.group_ufi_admin") \
            or self.env.user.has_group("ufi_shipping.group_ufi_operator")
        for rec in self:
            if not rec.bl_number:
                raise UserError("Type the master B/L number and press Master B/L received first.")
            invoices = rec._customer_invoices()
            unpaid = rec.charge_ids.filtered(lambda c: c.state == "to_invoice")
            paid = invoices and not unpaid and all(m.payment_state in PAID_STATES for m in invoices)
            if not paid:
                if not is_manager:
                    raise UserError("The customer has not paid every invoice for this booking. "
                                    "The operator or a UFI administrator must approve an early release.")
                rec.bl_release_approved_by = self.env.user
                rec.message_post(body=f"B/L released before full payment, approved by {self.env.user.name}.")
            rec.bl_released = True
            rec._sync_vehicle_states()

    def action_sail(self):
        for rec in self:
            if rec.state != "closed":
                raise UserError("Close the loading first.")
            rec._book_unused_space()
            rec.state = "shipped"
            rec._sync_vehicle_states()
            vessel = f" on {rec.vessel_id.name}" if rec.vessel_id else ""
            eta = f" Expected arrival: {rec.eta}." if rec.eta else ""
            rec._notify_customers(f"Booking {rec.name} has sailed{vessel}.{eta}")

    def action_done(self):
        self.write({"state": "done"})
        self._sync_vehicle_states()

    def action_cancel(self):
        for rec in self:
            if rec.state in ("closed", "shipped", "done"):
                raise UserError("A loaded booking cannot be cancelled.")
            rec.vehicle_ids.write({"booking_id": False, "loaded": False})
            rec._book_unused_space(reason="Cancellation / dead freight")
            rec.state = "cancel"

    def _sync_vehicle_states(self):
        for rec in self:
            if rec.state == "done":
                target = "closed"
            elif rec.bl_released and rec.state == "shipped":
                target = "transit"
            elif rec.bl_released:
                target = "payment"
            elif rec.bl_number and rec.state in ("closed", "shipped"):
                target = "bl"
            elif rec.export_papers_done and rec.state in ("closed", "shipped"):
                target = "customs"
            else:
                continue
            cars = rec.vehicle_ids.filtered("loaded")
            if target == "bl":  # a customer whose own B/L is released is ahead of the others
                ahead = cars.filtered(lambda c: c.house_bl_id.state == "released")
                ahead._advance_to("transit" if rec.state == "shipped" else "payment")
                cars -= ahead
            cars._advance_to(target)

    # ------------------------------------------------------------------
    # Lines to invoice
    # ------------------------------------------------------------------
    def _create_shipping_charges(self):
        Charge = self.env["ufi.charge"]
        for rec in self:
            freight = "roro_freight" if rec.booking_type == "roro" else "freight"
            size = rec.container_size if rec.booking_type == "container" else None
            for line in rec.customer_line_ids.filtered(lambda l: not l.charges_created):
                cars = rec.vehicle_ids.filtered(lambda v: v.loaded and v.partner_id == line.partner_id)
                if line.mode == "whole":
                    Charge._create_for(freight, line.partner_id, line.freight_price, booking=rec, container_size=size)
                    Charge._create_for("vanning", line.partner_id, line.vanning_price, booking=rec)
                else:
                    for car in cars:
                        Charge._create_for(freight, line.partner_id, line.freight_price, vehicle=car, booking=rec,
                                           container_size=size)
                        Charge._create_for("vanning", line.partner_id, line.vanning_price, vehicle=car, booking=rec)
                Charge._create_for("doc_fee", line.partner_id, line.doc_fee, booking=rec)
                line.charges_created = True

    def _split_charge(self, service_type, amount, trip=None, container=None):
        """One charge for a whole-container customer, or split per loaded car in a shared container."""
        self.ensure_one()
        Charge = self.env["ufi.charge"]
        whole = self.customer_line_ids.filtered(lambda l: l.mode == "whole")
        if whole and len(self.customer_line_ids) == 1:
            return Charge._create_for(service_type, whole.partner_id, amount, booking=self, trip=trip)
        cars = self.vehicle_ids.filtered("loaded") or self.vehicle_ids
        if container and container.vehicle_ids:
            cars = container.vehicle_ids.filtered("loaded") or container.vehicle_ids
        if not cars:
            raise UserError(f"Booking {self.name} has no cars to split the {service_type} charge over.")
        share = self.currency_id.round(amount / len(cars))
        charges = Charge
        for car in cars:
            charges |= Charge._create_for(service_type, car.partner_id, share, vehicle=car, booking=self, trip=trip)
        return charges

    def action_create_demurrage(self):
        for rec in self:
            if rec.demurrage_charged:
                raise UserError("Demurrage is already charged for this booking.")
            days = rec.container_days - rec.customer_free_days
            if len(rec.container_ids) > 1:  # every container has its own free days
                days = sum(max(d - rec.customer_free_days, 0) for d in rec.container_ids.mapped("days_used"))
            if days <= 0 or not rec.demurrage_rate:
                raise UserError("No demurrage to charge: free days are not used up, or no daily rate is set.")
            rec._split_charge("demurrage", days * rec.demurrage_rate)
            rec.demurrage_charged = True
            rec.message_post(body=f"Demurrage charged: {days} days at {rec.demurrage_rate} per day.")

    # ------------------------------------------------------------------
    # WIP: carrier cost waits in "Shipment costs in progress" until cars are loaded (P1.5)
    # ------------------------------------------------------------------
    def _wip_accounts_ok(self):
        c = self.company_id
        return c.ufi_wip_account_id and c.ufi_freight_cost_account_id and c.ufi_wip_journal_id

    def _wip_by_trip(self, moves=None):
        """{trip (empty = the shipping line's freight): amount in WIP}, for all entries or only for some."""
        self.ensure_one()
        domain = [("ufi_booking_id", "=", self.id), ("account_id", "=", self.company_id.ufi_wip_account_id.id),
                  ("parent_state", "=", "posted")]
        if moves is not None:
            domain.append(("move_id", "in", moves.ids))
        groups = self.env["account.move.line"].sudo()._read_group(domain, ["ufi_trip_id"], ["balance:sum"])
        return {trip: amount for trip, amount in groups if not self.currency_id.is_zero(amount)}

    def _release_wip(self, moves=None):
        """Move each loaded car's share from WIP to cost: freight to the freight cost account, drayage to the
        drayage cost account. With `moves` (a bill confirmed after closing) only that bill is shared out.
        The app makes these entries itself, so whoever closes the container needs no accounting rights."""
        for rec in self.sudo():
            if not rec._wip_accounts_ok():
                rec.message_post(body="WIP accounts are not set in Configuration, so no WIP release entry was made.")
                continue
            held = rec._wip_by_trip(moves)
            if not held:
                if moves is None:
                    rec.message_post(body="Nothing is held in WIP for this booking yet (no carrier bill posted "
                                          "with this booking on the WIP account).")
                continue
            loaded = rec.vehicle_ids.filtered("loaded")
            places = rec.max_cars if rec.booking_type == "container" else max(len(loaded), 1)
            c = rec.company_id
            lines, released = [], 0.0
            for trip, balance in held.items():
                per_place = rec.currency_id.round(balance / places)
                total = per_place * len(loaded)
                if rec.currency_id.is_zero(total):
                    continue
                account = (trip and rec._drayage_expense_account()) or c.ufi_freight_cost_account_id
                what = f"drayage {trip.name}" if trip else "freight"
                common = {"ufi_booking_id": rec.id, "ufi_trip_id": trip.id,
                          "partner_id": (trip.vendor_id or rec.carrier_id).id}
                for car in loaded:
                    lines.append((0, 0, dict(
                        common, name=f"{rec.name} {what} released for {car.chassis_number}", account_id=account.id,
                        debit=max(per_place, 0.0), credit=max(-per_place, 0.0), ufi_vehicle_id=car.id)))
                lines.append((0, 0, dict(
                    common, name=f"{rec.name} {what} WIP released", account_id=c.ufi_wip_account_id.id,
                    debit=max(-total, 0.0), credit=max(total, 0.0))))
                released += per_place
            if not lines:
                continue
            move = rec.env["account.move"].create({
                "move_type": "entry", "journal_id": c.ufi_wip_journal_id.id, "ref": f"{rec.name} WIP release",
                "line_ids": lines})
            move.action_post()
            rec.wip_per_place += released
            rec.wip_move_ids = [(4, move.id)]
            rec.invalidate_recordset(["wip_balance", "revenue", "cost", "profit"])

    def _drayage_expense_account(self):
        """The cost account on the Drayage service product (500006)."""
        product = self.env["ufi.charge"]._find_product("drayage").with_company(self.company_id)
        return product.product_tmpl_id._get_product_accounts()["expense"] if product \
            else self.env["account.account"]

    def _drayage_cost_account(self):
        """Where a transport vendor's drayage bill goes: WIP, or straight to cost when WIP cannot be used."""
        if self and self.state != "cancel" and self._wip_accounts_ok():
            return self.company_id.ufi_wip_account_id
        return self._drayage_expense_account() if self else self.env["account.account"]

    def _book_unused_space(self, reason="Unused container space"):
        for rec in self.sudo():  # an entry of the app itself, see _release_wip
            c = rec.company_id
            if not rec._wip_accounts_ok() or not c.ufi_unrecovered_account_id:
                continue
            balance = rec.wip_balance
            if rec.currency_id.is_zero(balance):
                continue
            move = rec.env["account.move"].create({
                "move_type": "entry", "journal_id": c.ufi_wip_journal_id.id, "ref": f"{rec.name} {reason}",
                "line_ids": [
                    (0, 0, {"name": f"{rec.name} {reason}", "account_id": c.ufi_unrecovered_account_id.id,
                            "debit": balance if balance > 0 else 0.0, "credit": -balance if balance < 0 else 0.0,
                            "ufi_booking_id": rec.id, "partner_id": rec.carrier_id.id}),
                    (0, 0, {"name": f"{rec.name} WIP cleared", "account_id": c.ufi_wip_account_id.id,
                            "debit": -balance if balance < 0 else 0.0, "credit": balance if balance > 0 else 0.0,
                            "ufi_booking_id": rec.id, "partner_id": rec.carrier_id.id}),
                ]})
            move.action_post()
            rec.wip_move_ids = [(4, move.id)]
            rec.invalidate_recordset(["wip_balance", "revenue", "cost", "profit"])
            rec.message_post(body=f"{reason}: {balance:,.0f} moved from WIP to {c.ufi_unrecovered_account_id.display_name}.")

    # ------------------------------------------------------------------
    def _notify_customers(self, text):
        for rec in self.filtered("notify_customers"):
            partners = rec.customer_line_ids.partner_id.filtered("email")
            if partners:
                rec.message_post(body=Markup("<p>%s</p>") % text, partner_ids=partners.ids,
                                 message_type="comment", subtype_xmlid="mail.mt_comment")
            else:
                rec.message_post(body=text)

    def action_open_profit(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window", "name": f"Profit {self.name}", "res_model": "ufi.profit.report",
            "view_mode": "pivot,list", "domain": [("booking_id", "=", self.id)],
        }

    def action_open_move_lines(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window", "name": "Invoices and bills", "res_model": "account.move.line",
            "view_mode": "list", "domain": [("ufi_booking_id", "=", self.id), ("parent_state", "=", "posted")],
        }


class UfiBookingCustomer(models.Model):
    _name = "ufi.booking.customer"
    _description = "Customer on a booking"
    _order = "booking_id, id"

    booking_id = fields.Many2one("ufi.booking", required=True, ondelete="cascade", index=True)
    partner_id = fields.Many2one("res.partner", "Customer", required=True)
    mode = fields.Selection([("whole", "Whole container (priced per container)"),
                             ("per_car", "Per car (shared container, priced per car)")],
                            required=True, default="per_car")
    freight_price = fields.Monetary("Freight price", currency_field="currency_id", required=True,
                                    help="Per container for whole container, per car for per car. RoRo: per car.")
    vanning_price = fields.Monetary("Vanning price", currency_field="currency_id",
                                    default=lambda self: self.env["ufi.charge"]._usual_price("vanning"))
    doc_fee = fields.Monetary("Documentation fee", currency_field="currency_id",
                              default=lambda self: self.env["ufi.charge"]._usual_price("doc_fee"))
    car_count = fields.Integer(compute="_compute_car_count")
    charges_created = fields.Boolean(readonly=True, copy=False)
    currency_id = fields.Many2one(related="booking_id.currency_id")

    _partner_uniq = models.Constraint("UNIQUE(booking_id, partner_id)", "This customer is already on the booking.")

    def _compute_car_count(self):
        for rec in self:
            rec.car_count = len(rec.booking_id.vehicle_ids.filtered(lambda v: v.partner_id == rec.partner_id))

    @api.constrains("freight_price", "mode", "booking_id")
    def _check_line(self):
        for rec in self:
            if rec.freight_price <= 0:
                raise ValidationError("A customer cannot be assigned to a booking at a freight price of 0.")
            lines = rec.booking_id.customer_line_ids
            if rec.booking_id.booking_type == "container" and len(lines) > 1 and "whole" in lines.mapped("mode"):
                raise ValidationError("A whole-container booking has only one customer. "
                                      "Use 'per car' for a shared container.")


class UfiBookingReports(models.Model):
    _inherit = "ufi.booking"

    @api.model
    def action_open_wip_report(self):
        account = self.env.company.ufi_wip_account_id
        if not account:
            raise UserError("Set the WIP account in Configuration > Accounts and defaults first.")
        return {
            "type": "ir.actions.act_window", "name": "Shipment costs in progress (WIP)",
            "res_model": "account.move.line", "view_mode": "list,pivot",
            "domain": [("account_id", "=", account.id), ("parent_state", "=", "posted")],
            "context": {"group_by": ["ufi_booking_id"]},
        }


class UfiBookingCarrierBill(models.Model):
    """The booking is the order to the shipping line: one button drafts the carrier's bill to WIP."""
    _inherit = "ufi.booking"

    carrier_bill_id = fields.Many2one("account.move", "Carrier bill", compute="_compute_carrier_bill")

    @api.depends("move_line_ids", "move_line_ids.move_id.state", "carrier_id")
    def _compute_carrier_bill(self):
        for rec in self:
            bills = rec.sudo().move_line_ids.move_id.filtered(
                lambda m: m.move_type == "in_invoice" and m.state != "cancel" and m.partner_id == rec.carrier_id) \
                if rec.id else self.env["account.move"]
            rec.carrier_bill_id = bills[:1].id

    def action_create_carrier_bill(self):
        self.ensure_one()
        if self.carrier_bill_id:
            bill = self.carrier_bill_id
        else:
            if not self.carrier_id:
                raise UserError("Choose the shipping line first.")
            if self.carrier_cost <= 0:
                raise UserError("Type the Expected carrier cost first (the price agreed with the shipping line).")
            account = self.company_id.ufi_wip_account_id
            if not account:
                raise UserError("The WIP accounts are not set yet. Press 'Set up WIP accounts' in step 2 of the "
                                "booking (or in Configuration), then press Create carrier bill again.")
            product = self.env["ufi.charge"]._find_product("freight", self.container_size)
            purchase_journal = self.env["account.journal"].search([
                ("type", "=", "purchase"), ("company_id", "=", self.company_id.id)], limit=1)
            bill = self.env["account.move"].create({
                "move_type": "in_invoice", "partner_id": self.carrier_id.id, "company_id": self.company_id.id,
                "journal_id": purchase_journal.id, "ref": self.carrier_reference,
                "invoice_date": fields.Date.context_today(self),
                "invoice_line_ids": [(0, 0, {
                    "product_id": product.id, "account_id": account.id, "quantity": 1,
                    "price_unit": self.carrier_cost, "ufi_booking_id": self.id,
                    "name": " / ".join(filter(None, [
                        f"Freight {self.name}", self.carrier_reference,
                        dict(self._fields["container_size"].selection).get(self.container_size), self.pod_id.name])),
                })],
            })
            # keep the WIP account even if the product's own expense account differs
            bill.invoice_line_ids.filtered("ufi_booking_id").account_id = account
            if self.env.context.get("ufi_record_bill"):
                self.message_post(body=f"Carrier bill recorded and confirmed for {self.carrier_cost:,.2f} (into WIP).")
            else:
                self.message_post(body=f"Draft carrier bill created for {self.carrier_cost:,.2f}. "
                                       "Check it against the shipping line's invoice, then confirm it.")
        return {"type": "ir.actions.act_window", "res_model": "account.move", "res_id": bill.id,
                "views": [[False, "form"]], "name": "Carrier bill"}
