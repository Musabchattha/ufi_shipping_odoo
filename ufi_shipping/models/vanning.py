"""4. Vanning: load parked cars into one empty container and seal it.

A vanning record is made by itself when an empty container arrives in the yard (Waiting). Its reference
(VAN-26-0001) comes from a sequence, and the booking number is read from the booking, never typed.
"""
from odoo import api, fields, models
from odoo.exceptions import UserError

YARD_STATES = ("in_yard", "ready")


class UfiVanning(models.Model):
    _name = "ufi.vanning"
    _description = "Vanning"
    _inherit = ["mail.thread"]
    _order = "state_order, cutoff, id"

    name = fields.Char("Vanning Reference", readonly=True, copy=False, default="New")
    container_id = fields.Many2one("ufi.booking.container", "Container", required=True, index=True,
                                   ondelete="cascade", domain=[("booking_id.booking_type", "=", "container")])
    booking_id = fields.Many2one(related="container_id.booking_id", store=True, index=True)
    carrier_reference = fields.Char(related="booking_id.carrier_reference", string="Booking number")
    destination_country_id = fields.Many2one(related="booking_id.destination_country_id", store=True,
                                             string="Destination")
    pod_id = fields.Many2one(related="booking_id.pod_id")
    cutoff = fields.Datetime(related="booking_id.cutoff", store=True, string="Cut-off")
    container_number = fields.Char(related="container_id.container_number", readonly=False)
    seal_number = fields.Char(related="container_id.seal_number", readonly=False)
    container_size = fields.Selection(related="container_id.container_size")
    max_cars = fields.Integer(related="container_id.max_cars", readonly=False, string="Cars per container")
    yard_position = fields.Char(related="container_id.yard_position", readonly=False)
    state = fields.Selection([("waiting", "Waiting"), ("loading", "Loading"), ("done", "Vanning Complete"),
                              ("cancel", "Cancelled")], default="waiting", required=True, tracking=True,
                             index=True, group_expand="_expand_states")
    state_order = fields.Integer(compute="_compute_state_order", store=True)
    loaded_ids = fields.One2many(related="container_id.vehicle_ids", string="Cars loaded")
    loaded_count = fields.Integer(related="container_id.loaded_count")
    candidate_ids = fields.Many2many("ufi.vehicle", compute="_compute_candidates", string="Cars in the yard")
    candidate_title = fields.Char(compute="_compute_candidates")
    progress_html = fields.Html(compute="_compute_progress_html", sanitize=False)
    warning_count = fields.Integer(compute="_compute_candidates")
    scan_chassis = fields.Char("Scan or type a chassis number")
    sealed_date = fields.Date(related="container_id.sealed_date")
    company_id = fields.Many2one(related="container_id.company_id", store=True)

    _container_uniq = models.Constraint("UNIQUE(container_id)", "This container already has a vanning record.")

    @api.depends("state")
    def _compute_state_order(self):
        order = {"loading": 0, "waiting": 1, "done": 2, "cancel": 3}
        for rec in self:
            rec.state_order = order.get(rec.state, 9)

    @api.model
    def _expand_states(self, states, domain):
        return ["waiting", "loading", "done"]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("name", "New") == "New":
                vals["name"] = self.env["ir.sequence"].next_by_code("ufi.vanning") or "New"
        return super().create(vals_list)

    def _compute_display_name(self):
        for rec in self:
            rec.display_name = f"{rec.name} · {rec.container_id.name or ''}".strip(" ·")

    # ------------------------------------------------------------------
    @api.depends("container_id", "booking_id.destination_country_id", "loaded_ids")
    def _compute_candidates(self):
        Vehicle = self.env["ufi.vehicle"]
        for rec in self:
            booking = rec.booking_id
            if rec.state in ("done", "cancel") or not booking:
                rec.candidate_ids, rec.candidate_title, rec.warning_count = Vehicle, False, 0
                continue
            cars = Vehicle.search([
                ("state", "in", YARD_STATES), ("loaded", "=", False), ("shipping_method", "=", "container"),
                "|", ("booking_id", "=", False), ("booking_id", "=", booking.id)])
            country, port = booking.destination_country_id, booking.pod_id

            def rank(car):
                same = (port and car.destination_port_id == port) or (
                    country and car.destination_port_id.country_id == country) or car.booking_id == booking
                return (0 if same else 1 if not car.destination_port_id else 2, car.checkin_date or fields.Datetime.now())
            rec.candidate_ids = cars.sorted(rank)
            rec.candidate_title = f"Cars for {country.name} in the yard" if country else "Cars in the yard"
            rec.warning_count = len(rec.candidate_ids.filtered(lambda c: not c.papers_ok or c.condition in (
                "failed", "in_repair")))

    @api.depends("loaded_count", "max_cars")
    def _compute_progress_html(self):
        for rec in self:
            boxes = "".join(
                f"<span class='o_ufi_vbar {'o_ufi_vbar_on' if i < rec.loaded_count else ''}'></span>"
                for i in range(max(rec.max_cars, 1)))
            rec.progress_html = (f"<div class='o_ufi_vbars'>{boxes}</div>"
                                 f"<div class='fw-bold mt-1'>{rec.loaded_count} of {rec.max_cars} cars loaded</div>")

    # ------------------------------------------------------------------
    def _check_open(self):
        for rec in self:
            if rec.state in ("done", "cancel"):
                raise UserError(f"{rec.name} is finished. Its container is sealed.")
            if not rec.container_id.empty_in_date:
                raise UserError("Vanning starts only when the empty container is in the yard.")
            if rec.booking_id.state not in ("open", "vanning"):
                raise UserError(f"Booking {rec.booking_id.display_name} is not confirmed or is already closed.")

    def _load(self, car):
        """Put one parked car into this container. Loading ends its parking stay (3.5)."""
        self.ensure_one()
        self._check_open()
        booking, box = self.booking_id, self.container_id
        if not car.partner_id:
            raise UserError(f"{car.chassis_number} has no customer. Add the customer on the car first.")
        if car.loaded:
            raise UserError(f"{car.chassis_number} is already loaded"
                            + (f" in {car.container_id.name}." if car.container_id else "."))
        if car.state not in YARD_STATES:
            raise UserError(f"{car.chassis_number} is not in the yard. Check it in at the gate first (Parking).")
        if car.booking_id and car.booking_id != booking and car.booking_id.state not in ("draft", "open", "cancel"):
            raise UserError(f"{car.chassis_number} is planned on booking {car.booking_id.display_name}, which is "
                            "already loading. Take it off that booking first.")
        if box.car_count >= box.max_cars:
            raise UserError(f"{box.name} already holds {box.max_cars} cars, its limit. Raise 'Cars per container' "
                            "if this car still fits.")
        car.write({"booking_id": booking.id, "container_id": box.id, "loaded": True,
                   "loading_sequence": booking.loaded_count + 1})
        car.current_stay_id.action_check_out()
        booking._ufi_customer_line_for(car.partner_id)
        if booking.state == "open":
            booking.state = "vanning"
        if self.state == "waiting":
            self.state = "loading"
        problems = []
        if not car.papers_ok:
            problems.append(car.papers_status)
        if car.condition in ("failed", "in_repair"):
            problems.append("inspection " + dict(car._fields["condition"].selection)[car.condition].lower())
        note = f" Warning: {', '.join(problems)}." if problems else ""
        self.message_post(body=f"Loaded {car.chassis_number} ({car.partner_id.name}).{note}")

    def action_open_renumber(self):
        self.ensure_one()
        return self.container_id.action_open_renumber()

    def action_scan(self):
        self.ensure_one()
        chassis = (self.scan_chassis or "").strip()
        if not chassis:
            raise UserError("Type or scan the chassis number first.")
        car = self.env["ufi.vehicle"].search([("chassis_number", "=ilike", chassis)], limit=1)
        if not car:
            raise UserError(f"No car with chassis number {chassis}.")
        self._load(car)
        self.scan_chassis = False
        return True

    def action_seal(self):
        """Enter the seal once: the container is Vanning Complete. Drayage and Invoice and B/L see it at once."""
        for rec in self:
            rec._check_open()
            box = rec.container_id
            if not box.vehicle_ids.filtered("loaded"):
                raise UserError("Load at least one car before sealing.")
            if not box.container_number:
                raise UserError("Type the container number first (normally entered by Drayage at pickup).")
            if not box.seal_number:
                raise UserError("Type the seal number first.")
            box.sealed_date = fields.Date.context_today(rec)
            rec.state = "done"
            box.vehicle_ids.filtered("loaded")._advance_to("vanned")
            rec.message_post(body=f"Sealed with seal {box.seal_number}.")
            booking = rec.booking_id
            booking.message_post(body=f"{box.name}: vanning complete ({rec.name}), seal {box.seal_number}.")
            booking._ufi_close_when_all_sealed()
        return True

    def action_cancel(self):
        for rec in self:
            if rec.loaded_count:
                raise UserError("Unload the cars first.")
        self.write({"state": "cancel"})
        self.booking_id._ufi_close_when_all_sealed()

    def action_open_booking(self):
        self.ensure_one()
        return self.booking_id.action_open_booking_form()


class UfiVehicleVanning(models.Model):
    _inherit = "ufi.vehicle"

    def action_vanning_load(self):
        vanning = self.env["ufi.vanning"].browse(self.env.context.get("ufi_vanning_id"))
        if not vanning:
            raise UserError("Open the vanning record first.")
        for car in self:
            vanning._load(car)
        return True

    def action_vanning_unload(self):
        """Take a car out again before the container is sealed. It goes back to its yard position."""
        for car in self:
            box = car.container_id
            if not car.loaded or not box:
                continue
            if box.sealed_date or box.booking_id.state not in ("open", "vanning"):
                raise UserError(f"{box.name} is sealed. A sealed container is not unloaded here.")
            last = self.env["ufi.yard.stay"].search([("vehicle_id", "=", car.id), ("state", "=", "out")],
                                                    order="checkout_date desc, id desc", limit=1)
            car.write({"loaded": False, "container_id": False, "booking_id": False, "loading_sequence": 0})
            if last:
                stay = last.copy({"state": "expected", "checkin_date": False, "checkout_date": False,
                                  "parking_charge_id": False, "source_trip_id": False})
                stay.action_check_in(slot=last.slot)
                stay.checkin_date = last.checkin_date
                if last.parking_charge_id and last.parking_charge_id.state == "to_invoice":
                    last.parking_charge_id.unlink()
                    last.parking_charge_id = False
            vanning = box.vanning_id
            if vanning:
                vanning.message_post(body=f"Unloaded {car.chassis_number}.")
                if not box.vehicle_ids.filtered("loaded") and vanning.state == "loading":
                    vanning.state = "waiting"
        return True


class UfiBookingVanning(models.Model):
    _inherit = "ufi.booking"

    def _ufi_close_when_all_sealed(self):
        """Every container is sealed, or marked not needed in Vanning: close the loading (lines to invoice,
        cost from WIP to the loaded cars). Otherwise Record sailing closes it."""
        for booking in self.filtered(lambda b: b.state in ("open", "vanning") and b.vehicle_ids.filtered("loaded")):
            pending = booking.container_ids.filtered(
                lambda c: not c.sealed_date and not c.vanning_ids.filtered(lambda v: v.state == "cancel"))
            if not pending and not booking.vehicle_ids.filtered(lambda v: not v.loaded):
                booking.action_close_vanning()

    def _ufi_customer_line_for(self, partner):
        """A car's customer becomes a customer of the booking when the car is loaded. Without a known price,
        Invoice and B/L lists the customer so the price is typed there."""
        self.ensure_one()
        if self.customer_line_ids.filtered(lambda l: l.partner_id == partner):
            return
        whole = self.share_mode == "whole" and not self.customer_line_ids
        # whole container: the booking's price per container. A price per car is typed in Invoice and B/L.
        price = self.suggested_price if whole else 0
        if price <= 0:
            self.message_post(body=f"{partner.name} has cars on this booking but no freight price yet. "
                                   "Add it in Invoice and B/L.")
            return
        self.env["ufi.booking.customer"].create({
            "booking_id": self.id, "partner_id": partner.id, "mode": "whole" if whole else "per_car",
            "freight_price": price})
