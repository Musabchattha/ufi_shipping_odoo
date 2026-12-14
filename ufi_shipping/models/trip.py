from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

TRIP_TYPES = [("truck", "Truck trip"), ("pickup", "Auction pickup"), ("drayage", "Drayage")]
SEQ_CODES = {"truck": "ufi.trip.truck", "pickup": "ufi.trip.pickup", "drayage": "ufi.trip.drayage"}
SERVICE_BY_TYPE = {"truck": "transport", "pickup": "pickup", "drayage": "drayage"}
ACTIVE_STATES = ("planned", "picked_up", "on_way", "delivered")


class UfiTrip(models.Model):
    """Any road movement of cars: truck trip (TRP-), auction pickup by driver (PU-) or drayage (DRY-)."""
    _name = "ufi.trip"
    _description = "Trip"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "date_start desc, id desc"

    name = fields.Char("Trip number", readonly=True, copy=False, default="New",
                       help="Automatic when saved. Cannot be typed or reused.")
    trip_type = fields.Selection(TRIP_TYPES, required=True, default="truck", tracking=True)
    state = fields.Selection(
        [("draft", "Draft"), ("planned", "Planned"), ("picked_up", "Picked up"), ("on_way", "On the way"),
         ("delivered", "Delivered"), ("done", "Done"), ("cancel", "Cancelled")],
        default="draft", required=True, tracking=True, index=True)
    date_start = fields.Datetime("Start", required=True, default=fields.Datetime.now, tracking=True)
    date_end = fields.Datetime("Planned end", required=True, default=fields.Datetime.now, tracking=True)
    operator = fields.Selection([("own", "Own truck and driver"), ("vendor", "Vendor")], default="own", required=True)
    vendor_id = fields.Many2one("res.partner", "Vendor", domain=[("ufi_is_transport_vendor", "=", True)])
    driver_id = fields.Many2one("ufi.driver", "Driver", tracking=True)
    truck_id = fields.Many2one("ufi.fleet.unit", "Rigid truck", domain=[("unit_type", "=", "rigid")], tracking=True)
    head_id = fields.Many2one("ufi.fleet.unit", "Tractor head", domain=[("unit_type", "=", "head")], tracking=True)
    trailer_id = fields.Many2one("ufi.fleet.unit", "Trailer", domain=[("unit_type", "=", "trailer")], tracking=True)
    outbound_travel = fields.Selection(
        [("train", "Train"), ("shared_van", "Shared van"), ("carrier", "Riding on a carrier"), ("other", "Other")],
        "Outbound travel", help="Auction pickups: how the driver travels to the auction (to confirm).")
    booking_id = fields.Many2one("ufi.booking", "Booking (drayage)", index=True)
    customer_charge = fields.Monetary("Drayage price to customer", currency_field="currency_id",
                                      help="One drayage charge per container, split per car when shared.")
    line_ids = fields.One2many("ufi.trip.line", "trip_id", "Cars", copy=True)
    cost_ids = fields.One2many("ufi.trip.cost", "trip_id", "Trip costs")
    leg_ids = fields.One2many("ufi.trip.leg", "trip_id", "Legs")
    car_count = fields.Integer(compute="_compute_totals", store=True)
    total_cost = fields.Monetary(compute="_compute_totals", store=True, currency_field="currency_id")
    total_revenue = fields.Monetary(compute="_compute_totals", store=True, currency_field="currency_id")
    charge_ids = fields.One2many("ufi.charge", "trip_id", "Lines to invoice")
    notes = fields.Text()
    company_id = fields.Many2one("res.company", default=lambda self: self.env.company, required=True)
    currency_id = fields.Many2one(related="company_id.currency_id")

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("name", "New") == "New":
                code = SEQ_CODES[vals.get("trip_type") or "truck"]
                vals["name"] = self.env["ir.sequence"].next_by_code(code) or "New"
        return super().create(vals_list)

    def write(self, vals):
        if "trip_type" in vals and any(rec.trip_type != vals["trip_type"] and rec.name != "New" for rec in self):
            raise UserError("The trip type cannot be changed after the trip number is given. Cancel and create a new trip.")
        return super().write(vals)

    @api.depends("line_ids.charge", "cost_ids.amount", "leg_ids.vendor_charge", "leg_ids.extra_fees", "customer_charge")
    def _compute_totals(self):
        for rec in self:
            rec.car_count = len(rec.line_ids)
            rec.total_cost = sum(rec.cost_ids.mapped("amount")) + sum(rec.leg_ids.mapped("vendor_charge")) \
                + sum(rec.leg_ids.mapped("extra_fees"))
            rec.total_revenue = sum(rec.line_ids.mapped("charge")) + rec.customer_charge

    # ------------------------------------------------------------------
    # Checks: availability board, expired shaken/insurance, coupling
    # ------------------------------------------------------------------
    @api.constrains("truck_id", "head_id", "trailer_id", "driver_id", "date_start", "date_end", "state")
    def _check_availability(self):
        for rec in self:
            if rec.date_end < rec.date_start:
                raise ValidationError("The planned end is before the start.")
            if rec.state not in ACTIVE_STATES:
                continue
            if rec.truck_id and (rec.head_id or rec.trailer_id):
                raise ValidationError("Use either a rigid truck, or a tractor head with a trailer, not both.")
            if bool(rec.head_id) != bool(rec.trailer_id) and rec.trip_type != "drayage":
                raise ValidationError("A tractor head needs a trailer (and a trailer needs a head).")
            day = rec.date_start.date()
            for unit in rec.truck_id | rec.head_id | rec.trailer_id:
                if unit._is_expired(day):
                    raise ValidationError(f"{unit.code}: shaken or insurance has expired. The trip is blocked.")
            if rec.driver_id.licence_expiry and rec.driver_id.licence_expiry < day:
                raise ValidationError(f"Driver {rec.driver_id.name}: driving licence has expired.")
            overlap = [("id", "!=", rec.id), ("state", "in", ACTIVE_STATES),
                       ("date_start", "<", rec.date_end), ("date_end", ">", rec.date_start)]
            for field_name in ("truck_id", "head_id", "trailer_id"):
                unit = rec[field_name]
                if not unit:
                    continue
                clash = self.search(overlap + ["|", "|", ("truck_id", "=", unit.id), ("head_id", "=", unit.id),
                                               ("trailer_id", "=", unit.id)], limit=1)
                if clash:
                    raise ValidationError(f"{unit.code} is already on trip {clash.name} at that time.")
            if rec.driver_id and rec.trip_type != "pickup":
                clash = self.search(overlap + [("driver_id", "=", rec.driver_id.id)], limit=1)
                if clash:
                    raise ValidationError(f"Driver {rec.driver_id.name} is already on trip {clash.name} at that time.")

    @api.constrains("line_ids", "truck_id", "trailer_id")
    def _check_capacity(self):
        for rec in self:
            unit = rec.truck_id or rec.trailer_id
            if unit and unit.capacity_cars and len(rec.line_ids) > unit.capacity_cars:
                raise ValidationError(f"{unit.code} carries at most {unit.capacity_cars} cars.")

    # ------------------------------------------------------------------
    # Status (the driver can press these on the phone)
    # ------------------------------------------------------------------
    def action_plan(self):
        for rec in self:
            if rec.operator == "own" and not rec.driver_id:
                raise UserError("Assign a driver first.")
            if rec.trip_type != "drayage" and not rec.line_ids:
                raise UserError("Add at least one car.")
            rec.state = "planned"
            rec._create_expected_stays()

    def _create_expected_stays(self):
        Stay = self.env["ufi.yard.stay"]
        for line in self.line_ids.filtered(lambda l: l.to_yard_id):
            if not Stay.search_count([("vehicle_id", "=", line.vehicle_id.id), ("state", "=", "expected")]):
                Stay.create({"vehicle_id": line.vehicle_id.id, "yard_id": line.to_yard_id.id,
                             "expected_date": self.date_end.date(), "source_trip_id": self.id})

    def action_picked_up(self):
        self.write({"state": "picked_up"})
        for rec in self.filtered(lambda r: r.trip_type == "pickup"):
            rec.line_ids.vehicle_id._advance_to("pickup")
        # cars leaving a yard on this trip are checked out
        for line in self.line_ids.filtered(lambda l: l.from_yard):
            line.vehicle_id.current_stay_id.action_check_out()

    def action_on_way(self):
        self.write({"state": "on_way"})

    def action_delivered(self):
        """Delivered finishes the trip: the lines to invoice are made in the same press."""
        self.write({"state": "delivered"})
        self.action_done()

    def _check_arrived(self):
        for rec in self.filtered(lambda r: r.state in ("planned", "picked_up", "on_way")):
            to_yard = rec.line_ids.filtered("to_yard_id")
            if to_yard and all(l.vehicle_id.current_stay_id.source_trip_id == rec for l in to_yard):
                rec.state = "delivered"
                rec.action_done()  # every car is checked in at the gate: the trip is finished

    def action_done(self):
        for rec in self:
            if rec.state == "done":
                continue
            rec._create_charges()
            rec.state = "done"

    def action_cancel(self):
        if any(c.state == "invoiced" for c in self.charge_ids):
            raise UserError("This trip is already invoiced.")
        self.charge_ids.unlink()
        self.env["ufi.yard.stay"].search([("source_trip_id", "in", self.ids), ("state", "=", "expected")]).write(
            {"state": "cancel"})
        self.write({"state": "cancel"})

    def action_reset(self):
        self.write({"state": "draft"})

    def _create_charges(self):
        Charge = self.env["ufi.charge"]
        for rec in self:
            service = SERVICE_BY_TYPE[rec.trip_type]
            for line in rec.line_ids.filtered(lambda l: l.charge and not l.charge_id):
                line.charge_id = Charge._create_for(service, line.partner_id, line.charge,
                                                    vehicle=line.vehicle_id, trip=rec, booking=rec.booking_id or None)
            if rec.trip_type == "drayage" and rec.customer_charge and rec.booking_id \
                    and not rec.charge_ids.filtered(lambda c: c.service_type == "drayage"):
                rec.booking_id._split_charge("drayage", rec.customer_charge, trip=rec)

    # ------------------------------------------------------------------
    def _cost_per_vehicle(self):
        """Split trip costs over the cars on the trip. Returns {vehicle: amount}."""
        self.ensure_one()
        cars = self.line_ids.vehicle_id
        if self.trip_type == "drayage" and self.booking_id:
            cars = self.booking_id.vehicle_ids.filtered("loaded") or self.booking_id.vehicle_ids
        result = {v: 0.0 for v in cars}
        shared = 0.0
        for cost in self.cost_ids:
            if cost.vehicle_id and cost.vehicle_id in result:
                result[cost.vehicle_id] += cost.amount
            else:
                shared += cost.amount
        shared += sum(self.leg_ids.mapped("vendor_charge")) + sum(self.leg_ids.mapped("extra_fees"))
        if cars:
            for v in cars:
                result[v] += shared / len(cars)
        return result


class UfiTripLine(models.Model):
    _name = "ufi.trip.line"
    _description = "Car on a trip"
    _order = "trip_id, sequence, id"

    sequence = fields.Integer(default=10)
    trip_id = fields.Many2one("ufi.trip", required=True, ondelete="cascade", index=True)
    trip_type = fields.Selection(related="trip_id.trip_type")
    vehicle_id = fields.Many2one("ufi.vehicle", "Car", required=True, index=True)
    partner_id = fields.Many2one(related="vehicle_id.partner_id", store=True, string="Customer")
    from_location = fields.Char("From")
    from_yard = fields.Boolean("Leaves a yard", help="The car is checked out of its yard when picked up.")
    to_location = fields.Char("To")
    to_yard_id = fields.Many2one("ufi.yard", "To yard", help="Creates an expected arrival at this yard.")
    charge = fields.Monetary("Price to customer", currency_field="currency_id")
    charge_id = fields.Many2one("ufi.charge", readonly=True, copy=False)
    condition_ok = fields.Boolean("Condition checked at pickup")
    damage_notes = fields.Char("Damage seen")
    cost_share = fields.Monetary("Cost share", compute="_compute_cost_share", currency_field="currency_id")
    currency_id = fields.Many2one(related="trip_id.currency_id")

    _vehicle_uniq = models.Constraint("UNIQUE(trip_id, vehicle_id)", "This car is already on the trip.")

    def _default_yard(self):
        """The yard cars go to when nothing else is said: the only yard, or the first one."""
        return self.env["ufi.yard"].search([], limit=1)

    @api.onchange("vehicle_id")
    def _onchange_vehicle_route(self):
        car = self.vehicle_id
        if not car:
            return
        if self.trip_id.trip_type == "pickup":
            if not self.from_location and car.auction_house_id:
                self.from_location = car.auction_house_id.name
            if not self.to_yard_id:
                self.to_yard_id = self._default_yard()
        elif car.current_stay_id and not self.from_location:
            self.from_location = car.current_stay_id.yard_id.name
            self.from_yard = True

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        # a car collected from an auction is expected at the yard, so it does not arrive "unexpected"
        for line in lines.filtered(lambda l: l.trip_id.trip_type == "pickup" and not l.to_yard_id
                                   and not l.to_location):
            line.to_yard_id = line._default_yard()
        return lines

    def _compute_cost_share(self):
        for trip in self.trip_id:
            split = trip._cost_per_vehicle()
            for line in self.filtered(lambda l: l.trip_id == trip):
                line.cost_share = split.get(line.vehicle_id, 0.0)
        for line in self.filtered(lambda l: not l.trip_id):
            line.cost_share = 0.0


class UfiTripCost(models.Model):
    _name = "ufi.trip.cost"
    _description = "Trip cost"

    trip_id = fields.Many2one("ufi.trip", required=True, ondelete="cascade", index=True)
    cost_type = fields.Selection(
        [("fuel", "Fuel"), ("toll", "Tolls"), ("plates", "Temporary plates"), ("travel", "Driver travel"),
         ("vendor", "Vendor charge"), ("waiting", "Waiting / late-gate fee"), ("other", "Other")],
        required=True, default="fuel")
    name = fields.Char("Note")
    vehicle_id = fields.Many2one("ufi.vehicle", "Only for car",
                                 help="Leave empty to share the cost over all cars on the trip.")
    unit_id = fields.Many2one("ufi.fleet.unit", "Truck / head / trailer",
                              help="Fuel and tolls follow the head or rigid truck; trailer repairs the trailer.")
    amount = fields.Monetary(required=True, currency_field="currency_id")
    date = fields.Date(default=fields.Date.context_today)
    currency_id = fields.Many2one(related="trip_id.currency_id")

    @api.onchange("cost_type")
    def _onchange_cost_type(self):
        if self.cost_type in ("fuel", "toll") and not self.unit_id:
            self.unit_id = self.trip_id.truck_id or self.trip_id.head_id


class UfiTripLeg(models.Model):
    """Drayage leg: 1 = empty pickup depot to yard, 2 = loaded return yard to port (P2.7)."""
    _name = "ufi.trip.leg"
    _description = "Drayage leg"
    _order = "trip_id, leg_type"

    trip_id = fields.Many2one("ufi.trip", required=True, ondelete="cascade", index=True)
    leg_type = fields.Selection([("1_empty", "Leg 1: empty pickup"), ("2_loaded", "Leg 2: loaded return")],
                                required=True)
    from_location = fields.Char("From")
    to_location = fields.Char("To")
    container_number = fields.Char()
    release_number = fields.Char("Release number")
    date = fields.Datetime()
    state = fields.Selection([("planned", "Planned"), ("done", "Done")], default="planned")
    waiting_hours = fields.Float("Waiting time (hours)")
    vendor_charge = fields.Monetary("Vendor charge (500006)", currency_field="currency_id")
    extra_fees = fields.Monetary("Waiting / chassis / late-gate fees (500007)", currency_field="currency_id")
    cutoff = fields.Datetime(related="trip_id.booking_id.cutoff")
    cutoff_risk = fields.Boolean(compute="_compute_cutoff_risk")
    currency_id = fields.Many2one(related="trip_id.currency_id")

    def _compute_cutoff_risk(self):
        now = fields.Datetime.now()
        for rec in self:
            days = rec.trip_id.company_id.ufi_vanning_check_days or 2
            rec.cutoff_risk = bool(rec.leg_type == "2_loaded" and rec.state != "done" and rec.cutoff
                                   and (rec.cutoff - now).total_seconds() < days * 86400)

    def action_done(self):
        self.write({"state": "done", "date": fields.Datetime.now()})
        # the booking learns when the empty arrived and when the loaded container went back (demurrage clock)
        today = fields.Date.context_today(self)
        for leg in self.filtered(lambda l: l.trip_id.booking_id):
            booking = leg.trip_id.booking_id
            vals = {}
            if leg.container_number and not booking.container_number:
                vals["container_number"] = leg.container_number
            if leg.leg_type == "1_empty" and not booking.container_out_date:
                vals["container_out_date"] = today
            if leg.leg_type == "2_loaded" and not booking.container_return_date:
                vals["container_return_date"] = today
            if vals:
                booking.write(vals)
            what = ("Empty container arrived at the yard" if leg.leg_type == "1_empty"
                    else "Loaded container returned to the port")
            booking.message_post(body=f"{what}{' (' + leg.container_number + ')' if leg.container_number else ''}.")
