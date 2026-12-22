from datetime import timedelta

from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

TRIP_TYPES = [("truck", "Truck trip"), ("pickup", "Auction pickup"), ("drayage", "Drayage")]
SEQ_CODES = {"truck": "ufi.trip.truck", "pickup": "ufi.trip.pickup", "drayage": "ufi.trip.drayage"}
SERVICE_BY_TYPE = {"truck": "transport", "pickup": "pickup", "drayage": "drayage"}
TRIP_HOURS = 4  # planned length of a new trip until someone types the real end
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
    date_end = fields.Datetime("Planned end", required=True, tracking=True,
                               default=lambda self: fields.Datetime.now() + timedelta(hours=TRIP_HOURS))
    operator = fields.Selection([("own", "Own truck and driver"), ("vendor", "Vendor")], default="own", required=True)
    vendor_id = fields.Many2one("res.partner", "Vendor", domain=[("ufi_is_transport_vendor", "=", True)])
    driver_id = fields.Many2one("ufi.driver", "Driver", tracking=True)
    truck_id = fields.Many2one("ufi.fleet.unit", "Rigid truck", domain=[("unit_type", "=", "rigid")], tracking=True)
    head_id = fields.Many2one("ufi.fleet.unit", "Tractor head", domain=[("unit_type", "=", "head")], tracking=True)
    trailer_id = fields.Many2one("ufi.fleet.unit", "Trailer", domain=[("unit_type", "=", "trailer")], tracking=True)
    outbound_travel = fields.Selection(
        [("train", "Train"), ("shared_van", "Shared van"), ("carrier", "Riding on a carrier"), ("other", "Other")],
        "Outbound travel", help="Auction pickups: how the driver travels to the auction (to confirm).")
    drayage_pattern = fields.Selection(
        [("round", "One container: its own truck for each move"),
         ("combined", "Two containers: take a loaded one to port, bring an empty one back")],
        "Kind of drayage", default="round", tracking=True)
    booking_id = fields.Many2one("ufi.booking", "Booking (drayage)", index=True)
    empty_booking_id = fields.Many2one("ufi.booking", "Booking of the empty container", index=True, tracking=True,
                                       help="The booking that will use the empty container this truck brings back.")
    empty_customer_charge = fields.Monetary(
        "Drayage price to customer (empty container)", currency_field="currency_id",
        help="The line to invoice is made when that container is closed, because its cars are known then.")
    empty_charged = fields.Boolean("Empty container's drayage is charged", readonly=True, copy=False)
    cost_split_html = fields.Html("Cost per booking", compute="_compute_cost_split", sanitize=False)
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
            if vals.get("date_start") and not vals.get("date_end"):
                vals["date_end"] = fields.Datetime.to_datetime(vals["date_start"]) + timedelta(hours=TRIP_HOURS)
        trips = super().create(vals_list)
        for trip in trips.filtered(lambda t: t.trip_type == "drayage" and not t.leg_ids):
            trip.leg_ids = [(0, 0, vals) for vals in trip._drayage_default_legs()]
        return trips

    # ------------------------------------------------------------------
    # Drayage: the two kinds of trip
    # ------------------------------------------------------------------
    def _drayage_default_legs(self):
        """The moves of this trip, in driving order. Nothing until the booking is chosen."""
        self.ensure_one()
        mine = self._origin.leg_ids
        legs, booking = [], self.booking_id._origin or self.booking_id
        if self.drayage_pattern == "combined":
            other, box = self.empty_booking_id._origin or self.empty_booking_id, None
            if booking:
                box = booking._next_container("2_loaded", planned=True, skip_legs=mine)
                legs.append(booking._drayage_leg_vals("2_loaded", box))
            if other:
                legs.append(other._drayage_leg_vals("1_empty", other._next_container(
                    "1_empty", planned=True, skip_legs=mine, skip=box)))
        elif booking:
            box = booking._next_container("1_empty", skip_legs=mine)
            if box and not box.empty_in_date:
                legs.append(booking._drayage_leg_vals("1_empty", box))
            else:
                box = booking._next_container("2_loaded", skip_legs=mine)
            legs.append(booking._drayage_leg_vals("2_loaded", box))
        return [dict(leg, sequence=10 * (i + 1)) for i, leg in enumerate(legs)]

    @api.onchange("trip_type", "drayage_pattern", "booking_id", "empty_booking_id")
    def _onchange_drayage_legs(self):
        if self.trip_type == "drayage" and not self.customer_charge and not self.charge_ids:
            self.customer_charge = self.env["ufi.charge"]._usual_price("drayage")
        if self.trip_type != "drayage" or self.leg_ids.filtered(
                lambda l: l.state == "done" or l.vendor_charge or l.extra_fees):
            return
        self.leg_ids = [(5, 0, 0)] + [(0, 0, vals) for vals in self._drayage_default_legs()]

    @api.constrains("trip_type", "drayage_pattern", "booking_id", "empty_booking_id")
    def _check_drayage_bookings(self):
        for rec in self.filtered(lambda t: t.trip_type == "drayage"):
            if "roro" in (rec.booking_id | rec.empty_booking_id).mapped("booking_type"):
                raise ValidationError("RoRo has no container, so it has no drayage.")

    def _drayage_bookings(self):
        """The bookings this truck works for: one, or two on a combined trip."""
        self.ensure_one()
        if self.drayage_pattern == "combined":
            return self.booking_id | self.empty_booking_id
        return self.booking_id

    def _booking_costs(self, vendor_only=False):
        """{booking: cost}. A cost typed on a leg belongs to that leg's booking. Trip costs (fuel, tolls, one
        vendor price for the whole trip) are shared equally between the bookings on the trip."""
        self.ensure_one()
        bookings = self._drayage_bookings()
        costs = self.cost_ids.filtered(lambda c: c.cost_type == "vendor") if vendor_only else self.cost_ids
        shared = sum(costs.mapped("amount"))
        if not bookings:
            return {bookings: shared + sum(l.vendor_charge + l.extra_fees for l in self.leg_ids)}
        result, left = {}, shared
        for i, booking in enumerate(bookings, 1):
            share = left if i == len(bookings) else self.currency_id.round(shared / len(bookings))
            left -= share
            result[booking] = share
        for leg in self.leg_ids:
            result[leg.booking_id if leg.booking_id in result else bookings[:1]] += leg.vendor_charge + leg.extra_fees
        return result

    @api.depends("trip_type", "drayage_pattern", "booking_id", "empty_booking_id", "cost_ids.amount",
                 "leg_ids.vendor_charge", "leg_ids.extra_fees", "leg_ids.booking_id")
    def _compute_cost_split(self):
        for rec in self:
            if rec.trip_type != "drayage" or len(rec._drayage_bookings()) < 2:
                rec.cost_split_html = False
                continue
            rec.cost_split_html = Markup("<ul class='mb-0'>%s</ul>") % Markup("").join(
                Markup("<li><b>%s</b>: %s</li>") % (booking.display_name, f"{amount:,.0f}")
                for booking, amount in rec._booking_costs().items())

    def _vendor_cost_items(self):
        """[(label, amount, booking)] to bill or accrue: one per booking for drayage, one per trip otherwise."""
        self.ensure_one()
        if self.trip_type == "drayage":
            return [(f"{self.name} {booking.display_name or ''}".strip(), amount, booking)
                    for booking, amount in self._booking_costs(vendor_only=True).items() if amount]
        amount = sum(self.cost_ids.filtered(lambda c: c.cost_type == "vendor").mapped("amount"))
        return [(f"{self.name} ({self.car_count} car(s))", amount, self.env["ufi.booking"])] if amount else []

    def write(self, vals):
        if "trip_type" in vals and any(rec.trip_type != vals["trip_type"] and rec.name != "New" for rec in self):
            raise UserError("The trip type cannot be changed after the trip number is given. Cancel and create a new trip.")
        res = super().write(vals)
        if vals.keys() & {"booking_id", "empty_booking_id", "drayage_pattern"}:
            self.leg_ids.filtered(lambda l: l.container_id and l.container_id.booking_id != l.booking_id).write(
                {"container_id": False, "container_number": False})
            self.leg_ids._fill_container()
        if vals.get("customer_charge"):  # the price was typed after the trip finished by itself
            for rec in self.filtered(lambda t: t.trip_type == "drayage" and t.state == "done"):
                rec._charge_drayage(rec.booking_id, rec.customer_charge, "2_loaded")
        return res

    @api.depends("line_ids.charge", "cost_ids.amount", "leg_ids.vendor_charge", "leg_ids.extra_fees", "customer_charge",
                 "empty_customer_charge", "drayage_pattern")
    def _compute_totals(self):
        for rec in self:
            rec.car_count = len(rec.line_ids)
            rec.total_cost = sum(rec.cost_ids.mapped("amount")) + sum(rec.leg_ids.mapped("vendor_charge")) \
                + sum(rec.leg_ids.mapped("extra_fees"))
            rec.total_revenue = sum(rec.line_ids.mapped("charge")) + rec.customer_charge \
                + (rec.empty_customer_charge if rec.drayage_pattern == "combined" else 0)

    # ------------------------------------------------------------------
    # Checks: availability board, expired shaken/insurance, coupling
    # ------------------------------------------------------------------
    @api.onchange("date_start")
    def _onchange_date_start(self):
        """Move the planned end along when the start is moved past it."""
        if self.date_start and (not self.date_end or self.date_end <= self.date_start):
            self.date_end = self.date_start + timedelta(hours=TRIP_HOURS)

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
            if rec.trip_type == "drayage" and rec.drayage_pattern == "combined" \
                    and not (rec.booking_id and rec.empty_booking_id):
                raise UserError("Choose both bookings: the loaded container going to the port, and the booking "
                                "that gets the empty container coming back.")
            rec.state = "planned"
            if rec.trip_type == "drayage" and rec.drayage_pattern == "combined":
                rec._take_over_moves()
            rec._create_expected_stays()

    def _take_over_moves(self):
        """The combined trip does these moves now: take them off the bookings' own trips, so none is done twice."""
        self.ensure_one()
        for leg in self.leg_ids.filtered("container_id"):
            double = (leg.container_id._drayage_legs(leg.leg_type) - leg).filtered(
                lambda l: l.state != "done" and l.trip_id.drayage_pattern != "combined"
                and not l.vendor_charge and not l.extra_fees)
            label = dict(leg._fields["leg_type"].selection)[leg.leg_type]
            for trip in double.trip_id:
                trip.message_post(body=f"{label} is now done by {self.name}, so it was removed from this trip.")
            double.unlink()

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
            rec._finish_legs()
            rec._create_charges()
            rec.state = "done"

    def _finish_legs(self):
        """Finishing the trip records its container moves too, so nobody has to press Done on each one."""
        self.ensure_one()
        todo = self.leg_ids.filtered(lambda l: l.state != "done")
        for leg in todo.filtered(lambda l: l.leg_type == "2_loaded" and l.booking_id):
            booking = leg.sudo().booking_id
            box = leg.sudo().container_id
            if not (box._ready_for_port() if box else booking.state in ("closed", "shipped", "done")):
                raise UserError(
                    f"{box.name or booking.display_name}: the container is not loaded and closed yet, so it cannot be at the port. "
                    "If only the empty container has arrived, press Done on that line and keep the trip open. "
                    "If another truck takes the loaded container, remove that line first.")
        todo.with_context(ufi_trip_finishing=True).action_done()

    def _finish_when_moved(self):
        """Every container move is recorded (on the booking or on this trip): close the trip and bill it,
        so no finished trip stays open."""
        for rec in self.filtered(lambda t: t.trip_type == "drayage" and t.state not in ("done", "cancel")):
            loaded = rec.leg_ids.filtered(lambda l: l.leg_type == "2_loaded")
            if loaded and all(l.state == "done" for l in rec.leg_ids) and all(
                    l.sudo().container_id._ready_for_port() if l.container_id
                    else l.sudo().booking_id.state in ("closed", "shipped", "done") for l in loaded):
                rec.action_done()

    def action_cancel(self):
        if any(c.state == "invoiced" for c in self.charge_ids):
            raise UserError("This trip is already invoiced.")
        self.charge_ids.unlink()
        self.env["ufi.yard.stay"].search([("source_trip_id", "in", self.ids), ("state", "=", "expected")]).write(
            {"state": "cancel"})
        self.write({"state": "cancel", "empty_charged": False})

    def action_reset(self):
        self.write({"state": "draft"})

    def _create_charges(self):
        Charge = self.env["ufi.charge"]
        for rec in self:
            service = SERVICE_BY_TYPE[rec.trip_type]
            for line in rec.line_ids.filtered(lambda l: l.charge and not l.charge_id):
                line.charge_id = Charge._create_for(service, line.partner_id, line.charge,
                                                    vehicle=line.vehicle_id, trip=rec, booking=rec.booking_id or None)
            if rec.trip_type == "drayage":
                rec._charge_drayage(rec.booking_id, rec.customer_charge, "2_loaded")
                if rec.drayage_pattern == "combined":
                    # its cars are not known yet: the line waits until that container is closed
                    if rec.sudo().empty_booking_id.state in ("closed", "shipped", "done"):
                        rec._charge_drayage(rec.empty_booking_id, rec.empty_customer_charge, "1_empty")

    def _charge_drayage(self, booking, amount, leg_type):
        self.ensure_one()
        if not booking or not amount:
            return
        # both containers of a combined trip can be on one booking, so the empty one has its own flag
        if leg_type == "1_empty":
            if self.empty_charged:
                return
            self.empty_charged = True
        elif self.charge_ids.filtered(lambda c: c.service_type == "drayage" and c.booking_id == booking):
            return
        box = self.leg_ids.filtered(lambda l: l.leg_type == leg_type and l.booking_id == booking).container_id[:1]
        booking._split_charge("drayage", amount, trip=self, container=box)

    # ------------------------------------------------------------------
    def _cost_per_vehicle(self):
        """Split trip costs over the cars on the trip. Returns {vehicle: amount}."""
        self.ensure_one()
        if self.trip_type == "drayage":
            result = {}
            for booking, amount in self._booking_costs().items():
                cars = booking.vehicle_ids.filtered("loaded") or booking.vehicle_ids
                for car in cars:
                    result[car] = result.get(car, 0.0) + amount / len(cars)
            return result
        cars = self.line_ids.vehicle_id
        result = {v: 0.0 for v in cars}
        shared = 0.0
        for cost in self.cost_ids:
            if cost.vehicle_id and cost.vehicle_id in result:
                result[cost.vehicle_id] += cost.amount
            else:
                shared += cost.amount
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
    condition_ok = fields.Boolean("Condition checked")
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
        if not self.charge and self.trip_id.trip_type in ("truck", "pickup"):
            self.charge = self.env["ufi.charge"]._usual_price(SERVICE_BY_TYPE[self.trip_id.trip_type])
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
    """One container move of a drayage trip: the empty from depot to yard, or the loaded from yard to port (P2.7)."""
    _name = "ufi.trip.leg"
    _description = "Drayage leg"
    _order = "trip_id, sequence, leg_type, id"

    trip_id = fields.Many2one("ufi.trip", required=True, ondelete="cascade", index=True)
    container_id = fields.Many2one("ufi.booking.container", "Container", index=True,
                                   domain="[('booking_id', '=', booking_id)]",
                                   help="Which container of the booking this truck moves.")
    sequence = fields.Integer(default=10)
    leg_type = fields.Selection([("1_empty", "Empty container to the yard"),
                                 ("2_loaded", "Loaded container to the port")], "Move", required=True)
    booking_id = fields.Many2one("ufi.booking", "Booking", compute="_compute_booking", store=True, index=True)
    from_location = fields.Char("From")
    to_location = fields.Char("To")
    container_number = fields.Char()
    release_number = fields.Char("Release number")
    date = fields.Datetime()
    state = fields.Selection([("planned", "Planned"), ("done", "Done")], default="planned")
    waiting_hours = fields.Float("Waiting time (hours)")
    vendor_charge = fields.Monetary("Vendor charge (500006)", currency_field="currency_id")
    extra_fees = fields.Monetary("Waiting / chassis / late-gate fees (500007)", currency_field="currency_id")
    cutoff = fields.Datetime(related="booking_id.cutoff")
    cutoff_risk = fields.Boolean(compute="_compute_cutoff_risk")
    currency_id = fields.Many2one(related="trip_id.currency_id")

    @api.depends("leg_type", "trip_id.booking_id", "trip_id.empty_booking_id", "trip_id.drayage_pattern")
    def _compute_booking(self):
        for rec in self:
            trip = rec.trip_id
            rec.booking_id = trip.empty_booking_id if trip.drayage_pattern == "combined" \
                and rec.leg_type == "1_empty" else trip.booking_id

    def _compute_cutoff_risk(self):
        now = fields.Datetime.now()
        for rec in self:
            days = rec.trip_id.company_id.ufi_vanning_check_days or 2
            rec.cutoff_risk = bool(rec.leg_type == "2_loaded" and rec.state != "done" and rec.cutoff
                                   and (rec.cutoff - now).total_seconds() < days * 86400)

    @api.model_create_multi
    def create(self, vals_list):
        legs = super().create(vals_list)
        legs._fill_container()
        return legs

    def _fill_container(self):
        """Choose the container when nobody did: the trip's own one, else the booking's next one."""
        for leg in self.filtered(lambda l: l.booking_id and not l.container_id):
            booking = leg.sudo().booking_id
            combined = leg.trip_id.drayage_pattern == "combined"
            same = (leg.trip_id.leg_ids - leg).sudo().container_id.filtered(lambda c: c.booking_id == booking)
            if same and not combined:
                leg.container_id = same[:1]
            else:
                leg.container_id = booking._next_container(leg.leg_type, planned=combined, skip_legs=leg, skip=same)
            if leg.container_id.container_number and not leg.container_number:
                leg.container_number = leg.container_id.container_number

    @api.onchange("container_id")
    def _onchange_container(self):
        self.container_number = self.container_id.container_number

    def action_done(self):
        for leg in self:
            if leg.booking_id.container_count > 1 and not leg.container_id:
                raise UserError(f"{leg.trip_id.name}: choose which container of {leg.booking_id.display_name} this is.")
        self.write({"state": "done", "date": fields.Datetime.now()})
        # the container and its booking learn when the empty arrived and when it went back loaded (demurrage clock)
        today = fields.Date.context_today(self)
        for leg in self.filtered("booking_id"):
            box, booking = leg.sudo().container_id, leg.sudo().booking_id
            vals = {}
            if leg.container_number and not box.container_number:
                vals["container_number"] = leg.container_number
            elif box.container_number and not leg.container_number:
                leg.container_number = box.container_number
            field = "empty_in_date" if leg.leg_type == "1_empty" else "returned_date"
            if not box[field]:
                vals[field] = today
            if box and vals:
                box.write(vals)
            what = ("Empty container received in the yard" if leg.leg_type == "1_empty"
                    else "Loaded container taken to the port")
            booking.message_post(body=f"{what}: {box.name or leg.container_number or '-'}.")
        if not self.env.context.get("ufi_trip_finishing"):
            self.trip_id._finish_when_moved()
