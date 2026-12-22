"""Several containers on one booking. Each container has its own number, seal, size, places and cars.

The booking keeps the carrier, dates, customers, cost (WIP) and invoices for all its containers.
A B/L can cover any containers, also from different bookings (see bl.py).
"""
from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError


class UfiBookingContainer(models.Model):
    _name = "ufi.booking.container"
    _description = "Container on a booking"
    _order = "booking_id, sequence, id"
    _rec_names_search = ["container_number", "booking_id.name", "booking_id.carrier_reference"]

    booking_id = fields.Many2one("ufi.booking", required=True, ondelete="cascade", index=True)
    sequence = fields.Integer(default=10)
    name = fields.Char(compute="_compute_name")
    container_number = fields.Char()
    seal_number = fields.Char()
    container_size = fields.Selection([("20", "20ft"), ("40", "40ft"), ("40hc", "40ft HC")], default="40")
    max_cars = fields.Integer("Places", default=7, help="1 to 7 cars, depending on car sizes.")
    vehicle_ids = fields.One2many("ufi.vehicle", "container_id", "Cars")
    car_count = fields.Integer("Car count", compute="_compute_cars", store=True)
    loaded_count = fields.Integer("Loaded", compute="_compute_cars", store=True)
    free_places = fields.Integer(compute="_compute_cars", store=True)
    bl_ids = fields.Many2many("ufi.bl", "ufi_bl_container_rel", "container_id", "bl_id", "Bills of lading", copy=False)
    bl_number = fields.Char("B/L", compute="_compute_bl")
    state = fields.Selection(related="booking_id.state")
    carrier_id = fields.Many2one(related="booking_id.carrier_id")
    pod_id = fields.Many2one(related="booking_id.pod_id")
    company_id = fields.Many2one(related="booking_id.company_id", store=True)
    empty_in_date = fields.Date("Empty received in yard", copy=False)
    returned_date = fields.Date("Loaded, at the port", copy=False)
    days_used = fields.Integer(compute="_compute_days_used")
    leg_ids = fields.One2many("ufi.trip.leg", "container_id", "Container moves")
    drayage_info = fields.Char("Drayage trip", compute="_compute_drayage_info", compute_sudo=True)

    @api.depends("empty_in_date", "returned_date")
    def _compute_days_used(self):
        today = fields.Date.context_today(self)
        for rec in self:
            rec.days_used = max(((rec.returned_date or today) - rec.empty_in_date).days, 0) \
                if rec.empty_in_date else 0

    @api.depends("leg_ids.trip_id.state", "leg_ids.trip_id.name")
    def _compute_drayage_info(self):
        labels = dict(self.env["ufi.trip"]._fields["state"].selection)
        for rec in self:
            trips = rec.leg_ids.trip_id.filtered(lambda t: t.state != "cancel")
            rec.drayage_info = ", ".join(f"{t.name} ({labels[t.state]})" for t in trips) or False

    # ------------------------------------------------------------------
    # Drayage of this one container
    # ------------------------------------------------------------------
    def _drayage_legs(self, leg_type):
        self.ensure_one()
        return self.leg_ids.filtered(lambda l: l.leg_type == leg_type and l.trip_id.state != "cancel")

    def _own_trip(self):
        """The open trip that brings this container in and takes it out again."""
        self.ensure_one()
        trips = self.leg_ids.trip_id
        if self.booking_id.container_count == 1:
            trips |= self.booking_id.drayage_main_trip_ids
        return trips.filtered(lambda t: t.drayage_pattern != "combined" and t.state not in ("done", "cancel"))[:1]

    def _ready_for_port(self):
        """Its booking is closed. With several containers, a loaded and sealed one may leave before the others."""
        self.ensure_one()
        return bool(self.booking_id.state in ("closed", "shipped", "done") or (
            self.booking_id.container_count > 1 and self.loaded_count and self.loaded_count == self.car_count and self.container_number and self.seal_number))

    def _record_move(self, leg_type):
        """Record that this container arrived (empty) or left for the port (loaded), on its drayage trip."""
        for rec in self:
            legs = rec._drayage_legs(leg_type)
            leg = (legs.filtered(lambda l: l.state != "done") or legs)[:1]
            if not leg:
                trip = rec._own_trip()
                if trip:
                    leg = self.env["ufi.trip.leg"].create(dict(
                        rec.booking_id._drayage_leg_vals(leg_type, rec), trip_id=trip.id,
                        sequence=20 if leg_type == "2_loaded" else 10))
                else:
                    trip = rec.booking_id._create_drayage_trip(
                        ["2_loaded"] if leg_type == "2_loaded" else ["1_empty", "2_loaded"], rec)
                    leg = trip.leg_ids.filtered(lambda l: l.leg_type == leg_type)
            if leg.state != "done":
                leg.action_done()

    def action_empty_arrived(self):
        self.filtered(lambda c: not c.empty_in_date)._record_move("1_empty")
        return True

    def action_open_drayage(self):
        """Open this container's drayage trip, or plan one."""
        self.ensure_one()
        trips = self.leg_ids.trip_id.filtered(lambda t: t.state != "cancel")
        trip = (trips.filtered(lambda t: t.state != "done") or trips)[:1]
        if not trip:
            trip = self.booking_id._create_drayage_trip(
                ["2_loaded"] if self.empty_in_date else ["1_empty", "2_loaded"], self)
        return {"type": "ir.actions.act_window", "res_model": "ufi.trip", "res_id": trip.id, "view_mode": "form",
                "views": [[False, "form"]], "name": "Drayage"}

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records.filtered(lambda c: c.empty_in_date or c.returned_date).booking_id._ufi_sync_container_dates()
        return records

    def write(self, vals):
        res = super().write(vals)
        if ("empty_in_date" in vals or "returned_date" in vals) and not self.env.context.get("ufi_from_booking"):
            self.booking_id._ufi_sync_container_dates()
        return res

    @api.depends("container_number", "booking_id.name", "booking_id.carrier_reference", "sequence")
    def _compute_name(self):
        for rec in self:
            if rec.container_number:
                rec.name = rec.container_number
            else:
                siblings = rec.booking_id.container_ids
                pos = (list(siblings).index(rec) + 1) if rec in siblings else 1
                rec.name = f"{rec.booking_id.display_name or 'New'} container {pos}"

    @api.depends("vehicle_ids", "vehicle_ids.loaded", "max_cars")
    def _compute_cars(self):
        for rec in self:
            rec.car_count = len(rec.vehicle_ids)
            rec.loaded_count = len(rec.vehicle_ids.filtered("loaded"))
            rec.free_places = max(rec.max_cars - rec.car_count, 0)

    def _compute_bl(self):
        for rec in self:
            rec.bl_number = ", ".join(rec.bl_ids.filtered(lambda b: b.state != "cancel").mapped("name")) or False

    @api.constrains("max_cars", "vehicle_ids")
    def _check_places(self):
        for rec in self:
            if not 1 <= rec.max_cars <= 7:
                raise ValidationError("A container holds 1 to 7 cars.")
            if len(rec.vehicle_ids) > rec.max_cars:
                raise ValidationError(f"{rec.name} holds at most {rec.max_cars} cars.")

    def unlink(self):
        if self.vehicle_ids.filtered("loaded"):
            raise UserError("This container has loaded cars. Unload them first.")
        return super().unlink()


class UfiVehicleContainer(models.Model):
    _inherit = "ufi.vehicle"

    container_id = fields.Many2one("ufi.booking.container", "Container", index=True, copy=False,
                                   domain="[('booking_id', '=', booking_id)]")
    container_number = fields.Char(related="container_id.container_number", store=True)

    def write(self, vals):
        res = super().write(vals)
        if "booking_id" in vals:
            self.filtered(lambda v: v.container_id and v.container_id.booking_id != v.booking_id).write(
                {"container_id": False})
        return res


class UfiBookingContainers(models.Model):
    _inherit = "ufi.booking"

    container_ids = fields.One2many("ufi.booking.container", "booking_id", "Containers")
    container_count = fields.Integer("Number of containers", compute="_compute_container_info", store=True,
                                     readonly=False, inverse="_inverse_container_count",
                                     default=lambda self: 0 if self.env.context.get("default_booking_type") == "roro" else 1,
                                     help="One carrier booking number can cover several containers.")
    empty_arrived_count = fields.Integer("Empty containers received", compute="_compute_arrived")
    all_empty_arrived = fields.Boolean(compute="_compute_arrived")
    max_cars = fields.Integer(compute="_compute_container_info", store=True, readonly=False)
    container_number = fields.Char(compute="_compute_container_info", store=True, readonly=False,
                                   inverse="_inverse_container_number")
    seal_number = fields.Char(compute="_compute_container_info", store=True, readonly=False,
                              inverse="_inverse_container_number")

    @api.depends("container_ids", "container_ids.max_cars", "container_ids.container_number",
                 "container_ids.seal_number", "booking_type")
    def _compute_container_info(self):
        for rec in self:
            lines = rec.container_ids
            rec.container_count = len(lines) or (1 if rec.booking_type == "container" else 0)
            if lines:
                rec.max_cars = sum(lines.mapped("max_cars"))
                rec.container_number = ", ".join(n for n in lines.mapped("container_number") if n) or False
                rec.seal_number = ", ".join(n for n in lines.mapped("seal_number") if n) or False
            else:
                rec.max_cars = rec.max_cars
                rec.container_number = rec.container_number
                rec.seal_number = rec.seal_number

    @api.depends("container_ids.empty_in_date", "container_out_date")
    def _compute_arrived(self):
        for rec in self:
            boxes = rec.container_ids
            rec.empty_arrived_count = len(boxes.filtered("empty_in_date"))
            rec.all_empty_arrived = rec.empty_arrived_count == len(boxes) if boxes else bool(rec.container_out_date)

    def _inverse_container_count(self):
        """Typing the number of containers adds lines, or removes containers that are still untouched."""
        for rec in self.filtered(lambda b: b.booking_type == "container" and b.container_count > 0):
            wanted, boxes = rec.container_count, rec.container_ids
            if wanted > 20:
                raise ValidationError("A booking holds at most 20 containers here. Check the number.")
            for _i in range(wanted - len(boxes)):
                rec._ufi_first_container({"container_number": False, "seal_number": False} if wanted > 1 else
                                         {"container_number": rec.container_number, "seal_number": rec.seal_number})
            if wanted < len(boxes):
                unused = boxes.filtered(lambda c: not (c.vehicle_ids or c.container_number or c.empty_in_date
                                                       or c.leg_ids or c.bl_ids))
                extra = len(boxes) - wanted
                if len(unused) < extra:
                    raise ValidationError("Some of these containers are already in use. Delete the line of the "
                                          "container you do not need.")
                unused[-extra:].unlink()

    def _ufi_recount_places(self):
        """The total typed on the form was for one container: with several, count the places of the lines."""
        several = self.filtered(lambda b: len(b.container_ids) > 1)
        if several:
            self.env.add_to_compute(self._fields["max_cars"], several)

    def _ufi_sync_container_dates(self):
        """Booking dates from its containers: first empty in, and last one at the port once all have gone."""
        for rec in self:
            boxes = rec.container_ids
            # while the booking is filling, every container still has to go; after closing, only the loaded ones
            closed = rec.state in ("closed", "shipped", "done")
            used = (closed and boxes.filtered("loaded_count")) or boxes
            arrived = [d for d in boxes.mapped("empty_in_date") if d]
            back = [d for d in used.mapped("returned_date") if d]
            rec.with_context(ufi_from_container=True).write({
                "container_out_date": min(arrived) if arrived else False,
                "container_return_date": max(back) if back and len(back) == len(used) else False})

    def _next_container(self, leg_type, planned=False, skip_legs=None, skip=None):
        """The container the next truck is for. `planned`: also one that only has its own trip planned, because a
        combined trip takes that move over."""
        self.ensure_one()
        boxes = self.container_ids - (skip or self.env["ufi.booking.container"])
        done_field = "empty_in_date" if leg_type == "1_empty" else "returned_date"

        def legs(box):
            found = box._drayage_legs(leg_type)
            return found - skip_legs if skip_legs else found
        free = boxes.filtered(lambda c: not c[done_field] and not legs(c).filtered(
            lambda l: not planned or l.trip_id.drayage_pattern == "combined" or l.state == "done"))
        if leg_type == "2_loaded":
            free = free.filtered("loaded_count") or free
        if not free and len(self.container_ids) == 1:
            free = boxes
        return (free.filtered(lambda c: not legs(c)) or free)[:1]

    def _inverse_container_number(self):
        """Typing one number on the booking fills its only container (one-container bookings)."""
        for rec in self.filtered(lambda b: b.booking_type == "container"):
            if len(rec.container_ids) > 1:
                continue
            vals = {"container_number": rec.container_number, "seal_number": rec.seal_number}
            if rec.container_ids:
                rec.container_ids.write(vals)
            else:
                rec._ufi_first_container(vals)

    def _ufi_first_container(self, extra=None):
        self.ensure_one()
        vals = {"booking_id": self.id, "container_size": self.container_size or "40",
                "max_cars": min(max(self.max_cars or 7, 1), 7)}
        vals.update(extra or {})
        return self.env["ufi.booking.container"].create(vals)

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        for rec in records.filtered(lambda b: b.booking_type == "container" and not b.container_ids):
            rec._ufi_first_container({"container_number": rec.container_number, "seal_number": rec.seal_number})
        records._ufi_recount_places()
        for rec in records.filtered(lambda b: len(b.container_ids) == 1 and (
                b.container_out_date or b.container_return_date)):
            rec.container_ids.with_context(ufi_from_booking=True).write({
                "empty_in_date": rec.container_out_date, "returned_date": rec.container_return_date})
        return records

    @api.constrains("max_cars", "booking_type")
    def _check_max_cars(self):
        for rec in self:
            if rec.booking_type == "container" and not 1 <= rec.max_cars <= 7 * max(len(rec.container_ids), 1):
                raise ValidationError("A container holds 1 to 7 cars.")

    def write(self, vals):
        # the places come from the container lines; a stale total from the form must not fight them
        if "max_cars" in vals and len(self) == 1 and self.container_ids and (
                "container_ids" in vals or len(self.container_ids) > 1 or not 1 <= vals["max_cars"] <= 7):
            vals = dict(vals)
            vals.pop("max_cars")
        res = super().write(vals)
        if "container_count" in vals:
            self._ufi_recount_places()
        # one-container booking: changing the places on the booking changes its container
        if "max_cars" in vals and not self.env.context.get("ufi_from_container"):
            for rec in self.filtered(lambda b: len(b.container_ids) == 1 and b.container_ids.max_cars != vals["max_cars"]):
                rec.container_ids.max_cars = vals["max_cars"]
        if not self.env.context.get("ufi_from_container"):
            dates = {new: vals[old] for old, new in (("container_out_date", "empty_in_date"),
                                                    ("container_return_date", "returned_date")) if old in vals}
            if dates:
                self.filtered(lambda b: len(b.container_ids) == 1).container_ids.with_context(
                    ufi_from_booking=True).write(dates)
        if "container_size" in vals:
            self.container_ids.filtered(lambda c: not c.vehicle_ids.filtered("loaded")).write(
                {"container_size": vals["container_size"]})
        return res

    def action_add_container(self):
        self.ensure_one()
        if self.state not in ("draft", "open", "vanning"):
            raise UserError("Containers can only be added before the booking is closed.")
        self._ufi_first_container({"container_number": False, "seal_number": False})
        return True

    def _ufi_assign_containers(self):
        """Loaded cars without a container go to the only container, or to the first one with room."""
        for rec in self.filtered(lambda b: b.booking_type == "container"):
            if not rec.container_ids:
                rec._ufi_first_container({"container_number": rec.container_number, "seal_number": rec.seal_number})
            for car in rec.vehicle_ids.filtered(lambda v: v.loaded and not v.container_id):
                box = rec.container_ids.filtered(lambda c: c.free_places > 0)[:1]
                if len(rec.container_ids) > 1 or not box:
                    raise UserError(f"Car {car.chassis_number} is loaded but has no container. "
                                    "Scan it again and pick its container.")
                car.container_id = box

    def action_close_vanning(self):
        for rec in self.filtered(lambda b: b.booking_type == "container" and b.state in ("open", "vanning")):
            missing = rec.vehicle_ids.filtered(lambda v: not v.loaded)
            if not missing:
                rec._ufi_assign_containers()
                used = rec.container_ids.filtered("loaded_count")
                bad = used.filtered(lambda c: not c.container_number or not c.seal_number)
                if bad:
                    raise UserError("Type the container number and seal number for: "
                                    + ", ".join(bad.mapped("name")) + ".")
        res = super().action_close_vanning()
        self.filtered(lambda b: len(b.container_ids) > 1)._ufi_sync_container_dates()
        return res
