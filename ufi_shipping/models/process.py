"""Separate processes, joined through the container and the car (1.14).

Booking reserves containers. Drayage moves them. Parking holds cars and containers (with inspections and
repairs). Vanning loads one container and seals it. Invoice and B/L collects the money. Each process has its
own screens and records; the container line and the car are shared, so nothing is typed twice.
"""
import re

from markupsafe import escape

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from .car_names import container_number_problem as _number_problem

# Where a container is, in the words of the process that has it now.
PROCESS_STAGES = [
    ("draft", "Booking not confirmed"),
    ("pickup", "Ready for Pickup at Port"),
    ("on_road", "On the road to the yard"),
    ("waiting", "In yard, waiting for vanning"),
    ("loading", "Vanning in progress"),
    ("sealed", "Vanning Complete"),
    ("to_port", "On the road to the port"),
    ("at_port", "Delivered, ready to sail"),
    ("sailed", "Sailed"),
    ("done", "Closed"),
    ("cancel", "Cancelled"),
]
TRUCK_STATES = ("planned", "picked_up", "on_way", "delivered", "done")

def container_number_problem(number):
    """'' when the number looks right (4 letters, 7 digits, check digit), else what is wrong."""
    return _number_problem(number) or ""


class ResPartnerProcess(models.Model):
    _inherit = "res.partner"

    ufi_is_forwarder = fields.Boolean("Forwarder")


class ResCompanyProcess(models.Model):
    _inherit = "res.company"

    ufi_pair_days = fields.Integer(
        "Suggest combined trips when cut-off is within (days)", default=7,
        help="Drayage trip board: a loaded container is paired with an empty one when its cut-off is this close "
             "(to confirm with operations).")
    ufi_unique_positions = fields.Boolean(
        "One car or container per yard position",
        help="On: a position (for example A-03) can hold only one car or one container at a time. Off: positions "
             "are areas that hold many (to confirm with operations).")
    ufi_service_fee_product_ids = fields.Many2many(
        "product.product", "ufi_company_service_fee_product_rel", "company_id", "product_id",
        "Services printed as one Container Service Fee",
        domain=[("ufi_service_type", "!=", False)],
        help="Empty: every service keeps its own invoice line (as before). Chosen services (for example vanning, "
             "export certificate and drayage) are printed as one 'Container Service Fee' line per car, but only "
             "when they use the same income account and the same taxes. The amounts stay separate for reports.")


class ResConfigProcess(models.TransientModel):
    _inherit = "res.config.settings"

    ufi_pair_days = fields.Integer(related="company_id.ufi_pair_days", readonly=False)
    ufi_unique_positions = fields.Boolean(related="company_id.ufi_unique_positions", readonly=False)
    ufi_service_fee_product_ids = fields.Many2many(related="company_id.ufi_service_fee_product_ids", readonly=False)


class UfiBookingProcess(models.Model):
    """1. Booking: route, carrier, dates and the number of containers. No trucks, no loading here."""
    _inherit = "ufi.booking"

    forwarder_id = fields.Many2one("res.partner", "Forwarder", tracking=True,
                                   domain=[("ufi_is_forwarder", "=", True)])
    share_mode = fields.Selection([("whole", "Whole container (one customer)"),
                                   ("shared", "Shared (several customers)")], "Use", default="shared",
                                  tracking=True)
    customer_id = fields.Many2one("res.partner", "Customer", tracking=True,
                                  domain=[("ufi_is_carrier", "=", False), ("ufi_is_forwarder", "=", False),
                                          ("ufi_is_transport_vendor", "=", False),
                                          ("ufi_is_inspection_company", "=", False),
                                          ("ufi_is_auction_house", "=", False)],
                                  help="Optional. Each car keeps its own customer; a stock booking gets "
                                       "customers when cars are loaded.")
    window_from = fields.Date("Preferred shipping window from", tracking=True)
    window_to = fields.Date("Preferred shipping window to", tracking=True)
    cy_open_date = fields.Datetime("CY Open Date", tracking=True,
                                   help="From when the port takes loaded containers. Editable after confirming.")
    booked_by_id = fields.Many2one("res.users", "Booked by", default=lambda self: self.env.user, tracking=True)
    source_country_id = fields.Many2one("res.country", "Source country", compute="_compute_source_country",
                                        store=True, readonly=False)
    sailed_date = fields.Date("Sailed on", tracking=True, copy=False)
    vanning_ids = fields.One2many("ufi.vanning", "booking_id", "Vanning")
    vanning_count = fields.Integer(compute="_compute_vanning_count")
    process_containers_html = fields.Html("Containers now", compute="_compute_process_containers_html",
                                          sanitize=False)

    @api.depends("pol_id", "pol_id.country_id")
    def _compute_source_country(self):
        for rec in self:
            rec.source_country_id = rec.pol_id.country_id or rec.source_country_id

    def _compute_vanning_count(self):
        for rec in self:
            rec.vanning_count = len(rec.vanning_ids)

    @api.depends("container_ids.process_stage", "container_ids.container_number", "container_ids.now_in")
    def _compute_process_containers_html(self):
        labels = dict(PROCESS_STAGES)
        tone = {"pickup": "warning", "on_road": "info", "waiting": "secondary", "loading": "info",
                "sealed": "success", "to_port": "info", "at_port": "success", "sailed": "success"}
        for rec in self:
            rows = []
            for i, box in enumerate(rec.container_ids, 1):
                number = escape(box.container_number) if box.container_number \
                    else '<i class="text-muted">number comes at pickup</i>'
                rows.append(
                    f"<tr><td>{i}</td><td>{number}</td><td><span class='badge rounded-pill "
                    f"text-bg-{tone.get(box.process_stage, 'light')}'>{labels.get(box.process_stage, '')}</span>"
                    f"</td><td>{escape(box.now_in or '')}</td></tr>")
            rec.process_containers_html = (
                "<table class='table table-sm o_ufi_proc_table mb-0'><thead><tr><th>Line</th><th>Container number"
                "</th><th>Stage</th><th>Now in</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
            ) if rows else False

    @api.constrains("window_from", "window_to")
    def _check_window(self):
        for rec in self:
            if rec.window_from and rec.window_to and rec.window_to < rec.window_from:
                raise ValidationError("The shipping window ends before it starts.")

    @api.onchange("customer_id")
    def _onchange_customer_whole(self):
        if self.customer_id:
            self.share_mode = "whole"

    # confirming needs the carrier booking number and the cut-off (1.6)
    @api.depends("name", "carrier_reference")
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = (rec.carrier_reference or "").strip() or rec.name

    @api.constrains("carrier_reference", "carrier_id")
    def _check_carrier_reference_unique(self):
        for rec in self.filtered(lambda b: b.carrier_reference and b.state != "cancel"):
            twin = self.search([("id", "!=", rec.id), ("state", "!=", "cancel"), ("carrier_id", "=", rec.carrier_id.id),
                                ("carrier_reference", "=ilike", rec.carrier_reference.strip())], limit=1)
            if twin:
                raise ValidationError(f"Booking number {rec.carrier_reference} of {rec.carrier_id.name} is already "
                                      f"used on {twin.name}. One booking number can hold several containers: add the "
                                      "containers to that booking instead.")

    def action_confirm(self):
        for rec in self:
            if rec.booking_type == "container" and not rec.cutoff:
                raise UserError("Type the Cut-Off Date first. The drayage trip board plans trucks by it.")
        return super().action_confirm()

    def _ufi_auto_confirm(self):
        # a container booking is confirmed by itself only once its cut-off is known too
        return super(UfiBookingProcess, self.filtered(
            lambda b: b.booking_type != "container" or b.cutoff))._ufi_auto_confirm()

    def write(self, vals):
        res = super().write(vals)
        if "cutoff" in vals and not self.env.context.get("ufi_no_auto_confirm"):
            self._ufi_auto_confirm()
        return res

    def action_record_sailing(self):
        """Booking's own last step. When every container in use is sealed, the loading is closed first."""
        for rec in self:
            if rec.state in ("open", "vanning"):
                open_vanning = rec.vanning_ids.filtered(lambda v: v.state == "loading")
                if open_vanning:
                    raise UserError("Vanning is still loading: " + ", ".join(open_vanning.mapped("name"))
                                    + ". Seal it first (Vanning menu).")
                if not rec.vehicle_ids.filtered("loaded"):
                    raise UserError("No car is loaded on this booking. Cancel it instead, or load cars first.")
                rec.action_close_vanning()
            if not rec.sailed_date:
                rec.sailed_date = fields.Date.context_today(rec)
            if rec.state == "closed":
                rec.action_sail()
        return True

    def action_open_renumber(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "res_model": "ufi.container.renumber", "view_mode": "form",
                "target": "new", "name": "Correct a container number",
                "context": {"default_booking_id": self.id,
                            "default_container_id": self.container_ids.filtered("container_number")[:1].id}}

    def action_open_vanning(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "name": f"Vanning {self.name}", "res_model": "ufi.vanning",
                "view_mode": "list,form", "views": [[False, "list"], [False, "form"]],
                "domain": [("booking_id", "=", self.id)]}

    def action_open_money(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "name": f"Invoice and B/L {self.name}", "res_model": "ufi.booking",
                "res_id": self.id, "view_mode": "form",
                "views": [[self.env.ref("ufi_shipping.ufi_booking_view_form_money").id, "form"]]}

    def action_open_guide(self):
        """The step-by-step screen of earlier versions, kept for RoRo bookings."""
        self.ensure_one()
        return {"type": "ir.actions.act_window", "name": self.name, "res_model": "ufi.booking",
                "res_id": self.id, "view_mode": "form",
                "views": [[self.env.ref("ufi_shipping.ufi_booking_view_form").id, "form"]]}

    def action_open_booking_form(self):
        self.ensure_one()
        if self.booking_type == "roro":
            return self.action_open_guide()
        return {"type": "ir.actions.act_window", "name": self.name, "res_model": "ufi.booking",
                "res_id": self.id, "view_mode": "form", "views": [[False, "form"]]}


class UfiContainerProcess(models.Model):
    """The shared container record: number and seal are stored once, here."""
    _inherit = "ufi.booking.container"

    yard_position = fields.Char("Yard position", copy=False,
                                help="Where the container stands in the yard, for example K-01.")
    sealed_date = fields.Date("Sealed on", copy=False, readonly=True)
    vanning_ids = fields.One2many("ufi.vanning", "container_id", "Vanning")
    vanning_id = fields.Many2one("ufi.vanning", "Current vanning", compute="_compute_vanning_id")
    process_stage = fields.Selection(PROCESS_STAGES, "Process stage", compute="_compute_process_stage", store=True,
                                     index=True)
    now_in = fields.Char("Now in", compute="_compute_now_in")
    yard_state = fields.Selection([("empty", "Empty"), ("loading", "Being loaded"),
                                   ("loaded", "Loaded, waits for truck")], compute="_compute_yard_state")
    number_problem = fields.Char("Number check", compute="_compute_number_problem")
    number_status = fields.Char("Container number", compute="_compute_number_status",
                                help="The shipping line gives only the booking number. The container number is typed by "
                                     "Drayage when the empty container is picked up.")
    drayage_ignored_ids = fields.Many2many(
        "ufi.booking.container", "ufi_container_pair_ignored_rel", "loaded_id", "empty_id",
        "Pairs ignored on the trip board")
    cutoff_warning = fields.Boolean(compute="_compute_cutoff_warning")
    cy_open_date = fields.Datetime(related="booking_id.cy_open_date")
    carrier_reference = fields.Char(related="booking_id.carrier_reference", string="Booking number")

    @api.depends("vanning_ids", "vanning_ids.state")
    def _compute_vanning_id(self):
        for rec in self:
            rec.vanning_id = rec.vanning_ids.filtered(lambda v: v.state != "cancel")[:1]

    def _truck_legs(self, leg_type):
        """Moves of this container on trips that have a truck (planned or later), not drafts."""
        self.ensure_one()
        return self.leg_ids.filtered(lambda l: l.leg_type == leg_type and l.trip_id.state in TRUCK_STATES)

    @api.depends("booking_id.state", "booking_id.container_count", "empty_in_date", "returned_date", "sealed_date",
                 "loaded_count", "car_count", "container_number", "seal_number",
                 "leg_ids.trip_id.state", "leg_ids.state", "vanning_ids.state")
    def _compute_process_stage(self):
        for rec in self:
            state = rec.booking_id.state
            vanning = rec.vanning_ids.filtered(lambda v: v.state != "cancel")[:1]
            if state in ("cancel", "done"):
                rec.process_stage = state
            elif state == "shipped":
                rec.process_stage = "sailed"
            elif rec.returned_date:
                rec.process_stage = "at_port"
            elif rec.loaded_count and rec._ready_for_port():
                rec.process_stage = "to_port" if rec._truck_legs("2_loaded").filtered(
                    lambda l: l.trip_id.state in ("picked_up", "on_way", "delivered")) else "sealed"
            elif rec.empty_in_date or rec.loaded_count:
                rec.process_stage = "loading" if (vanning.state == "loading" or rec.loaded_count) else "waiting"
            elif state == "draft":
                rec.process_stage = "draft"
            elif rec._truck_legs("1_empty").filtered(lambda l: l.trip_id.state in ("picked_up", "on_way")):
                rec.process_stage = "on_road"
            else:
                rec.process_stage = "pickup"

    @api.depends("process_stage", "yard_position", "vanning_ids.name", "leg_ids.trip_id.name", "leg_ids.trip_id.state")
    def _compute_now_in(self):
        for rec in self:
            stage = rec.process_stage
            if stage == "pickup":
                legs = rec._truck_legs("1_empty")
                rec.now_in = f"Drayage, {legs[:1].trip_id.name} planned" if legs else "Drayage, waiting for a trip"
            elif stage in ("on_road", "to_port"):
                legs = rec._truck_legs("1_empty" if stage == "on_road" else "2_loaded")
                rec.now_in = f"Drayage, {legs[:1].trip_id.name}"
            elif stage == "waiting":
                rec.now_in = f"Parking, position {rec.yard_position}" if rec.yard_position \
                    else "Parking, choose a position"
            elif stage == "loading":
                rec.now_in = f"Vanning, {rec.vanning_id.name}" if rec.vanning_id else "Vanning"
            elif stage == "sealed":
                legs = rec._truck_legs("2_loaded")
                where = f"Parking, position {rec.yard_position}" if rec.yard_position else "Parking"
                rec.now_in = f"{where}, {legs[:1].trip_id.name} planned" if legs else f"{where}, waits for a truck"
            elif stage == "at_port":
                rec.now_in = "Port, ready to sail"
            else:
                rec.now_in = False

    @api.depends("sealed_date", "loaded_count", "booking_id.state", "vanning_ids.state")
    def _compute_yard_state(self):
        for rec in self:
            if rec.sealed_date or (rec.loaded_count and rec.booking_id.state in ("closed", "shipped", "done")):
                rec.yard_state = "loaded"
            elif rec.loaded_count or rec.vanning_id.state == "loading":
                rec.yard_state = "loading"
            else:
                rec.yard_state = "empty"

    @api.depends("container_number")
    def _compute_number_problem(self):
        for rec in self:
            problem = container_number_problem(rec.container_number)
            if not problem and rec.container_number:
                twin = rec._number_twin(rec.container_number)
                if twin:
                    problem = f"Also on {twin.booking_id.display_name}: check for a duplicate"
            rec.number_problem = problem or False

    @api.depends("container_number", "process_stage")
    def _compute_number_status(self):
        for rec in self:
            if rec.container_number:
                rec.number_status = rec.container_number
            elif rec.process_stage in ("draft", "pickup", False):
                rec.number_status = "Number comes at pickup"
            else:
                rec.number_status = "Number not recorded"

    def _number_twin(self, number):
        self.ensure_one()
        clean = re.sub(r"[\s\-]", "", (number or "").upper())
        if not clean:
            return self.browse()
        others = self.search([("id", "!=", self._origin.id or 0), ("container_number", "!=", False),
                              ("booking_id.state", "not in", ("done", "cancel"))])
        return others.filtered(lambda c: re.sub(r"[\s\-]", "", c.container_number.upper()) == clean)[:1]

    @api.depends("cutoff", "process_stage", "leg_ids.trip_id.state")
    def _compute_cutoff_warning(self):
        now = fields.Datetime.now()
        for rec in self:
            days = rec.company_id.ufi_vanning_check_days or 2
            rec.cutoff_warning = bool(rec.cutoff and rec.process_stage == "sealed"
                                      and not rec._truck_legs("2_loaded")
                                      and (rec.cutoff - now).total_seconds() < days * 86400)

    def _ready_for_port(self):
        return bool(self.sealed_date) or super()._ready_for_port()

    @api.constrains("yard_position", "empty_in_date", "returned_date")
    def _check_yard_position(self):
        for rec in self.filtered(lambda c: c.yard_position and c.empty_in_date and not c.returned_date
                                 and c.company_id.ufi_unique_positions):
            other = rec._position_taken(rec.yard_position)
            if other:
                raise ValidationError(f"Position {rec.yard_position} already holds {other}.")

    def _position_taken(self, position):
        """What already stands on this position (a car or another container), or ''."""
        key = (position or "").strip().upper()
        if not key:
            return ""
        boxes = self.search([("id", "not in", self.ids), ("empty_in_date", "!=", False),
                             ("returned_date", "=", False), ("yard_position", "=ilike", key),
                             ("booking_id.state", "not in", ("done", "cancel", "shipped"))], limit=1)
        if boxes:
            return f"container {boxes.name}"
        stay = self.env["ufi.yard.stay"].search([("state", "=", "in"), ("slot", "=ilike", key)], limit=1)
        return f"car {stay.vehicle_id.chassis_number}" if stay else ""

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records.filtered("empty_in_date")._ufi_open_vanning()
        return records

    def write(self, vals):
        res = super().write(vals)
        if vals.get("empty_in_date"):
            self._ufi_open_vanning()
        if vals.get("returned_date"):  # the container left the yard: its position is free again
            self.filtered("yard_position").with_context(ufi_from_booking=True).write({"yard_position": False})
        return res

    def _ufi_open_vanning(self):
        """An empty container is in the yard: Vanning lists it as Waiting."""
        for rec in self.filtered(lambda c: c.booking_id.booking_type == "container" and not c.vanning_id
                                 and c.booking_id.state not in ("cancel", "done", "shipped")):
            self.env["ufi.vanning"].create({"container_id": rec.id})

    # ------------------------------------------------------------------
    # Drayage from the trip board
    # ------------------------------------------------------------------
    def _drop_draft_legs(self, leg_type):
        """Moves waiting on draft trips are taken over by the trip the board plans now."""
        for rec in self:
            drafts = rec.leg_ids.filtered(lambda l: l.leg_type == leg_type and l.trip_id.state == "draft"
                                          and l.state != "done" and not l.vendor_charge and not l.extra_fees)
            trips = drafts.trip_id
            drafts.unlink()
            trips.filtered(lambda t: not t.leg_ids and not t.charge_ids).unlink()
            # a draft trip whose other moves are all done (the empty it brought in): finish it, without a
            # drayage line, because the new trip charges the loaded move
            for trip in trips.exists().filtered(lambda t: all(l.state == "done" for l in t.leg_ids)):
                trip.write({"customer_charge": 0, "empty_customer_charge": 0})
                trip.action_done()

    def action_plan_collect(self):
        """One truck collects this empty container."""
        self.ensure_one()
        self._drop_draft_legs("1_empty")
        trip = self.booking_id._create_drayage_trip(["1_empty"], self)
        return self._open_trip(trip)

    def action_plan_deliver(self):
        """One truck takes this loaded container to the port."""
        self.ensure_one()
        if not self._ready_for_port():
            raise UserError(f"{self.name} is not sealed yet. Vanning seals it first.")
        self._drop_draft_legs("2_loaded")
        trip = self.booking_id._create_drayage_trip(["2_loaded"], self)
        return self._open_trip(trip)

    def _open_trip(self, trip):
        return {"type": "ir.actions.act_window", "res_model": "ufi.trip", "res_id": trip.id, "view_mode": "form",
                "views": [[False, "form"]], "name": "Drayage trip"}

    def action_open_renumber(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "res_model": "ufi.container.renumber", "view_mode": "form",
                "target": "new", "name": "Correct a container number",
                "context": {"default_booking_id": self.booking_id.id, "default_container_id": self.id}}

    def action_open_vanning(self):
        self.ensure_one()
        vanning = self.vanning_id
        if not vanning:
            if not self.empty_in_date:
                raise UserError("Vanning starts when the empty container is in the yard.")
            self._ufi_open_vanning()
            vanning = self.vanning_id
        return {"type": "ir.actions.act_window", "res_model": "ufi.vanning", "res_id": vanning.id,
                "view_mode": "form", "views": [[False, "form"]], "name": vanning.name}


class UfiTripProcess(models.Model):
    _inherit = "ufi.trip"

    drayage_kind = fields.Char("Type", compute="_compute_drayage_kind")

    @api.depends("trip_type", "drayage_pattern", "leg_ids.leg_type")
    def _compute_drayage_kind(self):
        for rec in self:
            kinds = set(rec.leg_ids.mapped("leg_type"))
            if rec.trip_type != "drayage":
                rec.drayage_kind = dict(rec._fields["trip_type"].selection).get(rec.trip_type)
            elif rec.drayage_pattern == "combined":
                rec.drayage_kind = "Combined: deliver loaded, collect empty"
            elif kinds == {"1_empty"}:
                rec.drayage_kind = "Single: collect empty"
            elif kinds == {"2_loaded"}:
                rec.drayage_kind = "Single: deliver loaded"
            else:
                rec.drayage_kind = "One container, both moves"

    def action_plan(self):
        self.leg_ids._check_container_open()
        return super().action_plan()

    def action_picked_up(self):
        self.leg_ids._check_container_open()
        return super().action_picked_up()

    def _pickup_legs(self):
        """Empty containers this trip collects and whose number is not known yet."""
        self.ensure_one()
        return self.leg_ids.filtered(lambda l: l.leg_type == "1_empty" and l.state != "done"
                                     and not (l.container_number or l.container_id.container_number))

    def action_record_pickup(self):
        """Picked up. On a drayage trip that collects empty containers, the container numbers are only known now:
        ask for one number per container, then record the pickup."""
        self.ensure_one()
        self.leg_ids._check_container_open()
        legs = self._pickup_legs() if self.trip_type == "drayage" else self.env["ufi.trip.leg"]
        if not legs:
            return self.action_picked_up()
        wizard = self.env["ufi.trip.pickup"].create({
            "trip_id": self.id,
            "line_ids": [fields.Command.create({"leg_id": leg.id}) for leg in legs],
        })
        return {
            "type": "ir.actions.act_window", "res_model": "ufi.trip.pickup", "res_id": wizard.id,
            "view_mode": "form", "target": "new",
            "name": "Empty container picked up: type the number on the container",
        }


class UfiTripLegProcess(models.Model):
    _inherit = "ufi.trip.leg"

    def _container_closed_reason(self, at_create=False):
        """Why this move can no longer happen, or ''. A container back at the port, sailed or on a closed booking
        belongs to the B/L stage and gets no new truck move."""
        self.ensure_one()
        box, booking = self.sudo().container_id, self.sudo().booking_id
        if self.state == "done" or not booking:
            return ""
        label = box.name or booking.display_name
        if booking.state in ("shipped", "done", "cancel"):
            what = dict(booking._fields["state"].selection)[booking.state].lower()
            return f"{label}: booking {booking.display_name} is {what}, so the container gets no more truck moves."
        if at_create:
            return ""
        if box and box.returned_date:
            return f"{label} is already back at the port (since {box.returned_date:%d %b})."
        if box and self.leg_type == "1_empty" and box.empty_in_date:
            return f"{label} is already in the yard, so it cannot be collected empty again."
        return ""

    def _check_container_open(self, at_create=False):
        reasons = [r for r in (leg._container_closed_reason(at_create) for leg in self) if r]
        if reasons:
            raise UserError("\n".join(reasons))

    @api.model_create_multi
    def create(self, vals_list):
        legs = super().create(vals_list)
        legs._check_container_open(at_create=True)
        return legs

    def write(self, vals):
        """A number typed on a container move reaches the booking's container (and Vanning) at once."""
        res = super().write(vals)
        if vals.get("container_number") and not self.env.context.get("ufi_pickup_sync"):
            # only fills an empty container; a different number stays a warning on the move to check
            for leg in self.filtered(lambda l: l.container_id and not l.sudo().container_id.container_number):
                leg.sudo().container_id.container_number = leg.container_number
        return res

    number_problem = fields.Char("Number check", compute="_compute_number_problem")

    @api.depends("container_number", "container_id")
    def _compute_number_problem(self):
        for rec in self:
            problem = container_number_problem(rec.container_number)
            if not problem and rec.container_number and rec.container_id:
                twin = rec.container_id._number_twin(rec.container_number)
                if twin:
                    problem = f"Also on {twin.booking_id.display_name}: check for a duplicate"
            rec.number_problem = problem or ("Format is correct" if rec.container_number else False)


class UfiYardStayProcess(models.Model):
    _inherit = "ufi.yard.stay"

    condition = fields.Selection(related="vehicle_id.condition")
    shipping_label = fields.Char(related="vehicle_id.shipping_label", string="Shipping")

    def action_open_car(self):
        self.ensure_one()
        return self.vehicle_id.action_open_parking_view()

    @api.constrains("slot", "state")
    def _check_slot_free(self):
        for rec in self.filtered(lambda s: s.state == "in" and s.slot
                                 and (s.yard_id.company_id or self.env.company).ufi_unique_positions):
            key = rec.slot.strip()
            twin = self.search([("id", "!=", rec.id), ("state", "=", "in"), ("slot", "=ilike", key),
                                ("yard_id", "=", rec.yard_id.id)], limit=1)
            if twin:
                raise ValidationError(f"Position {rec.slot} already holds car {twin.vehicle_id.chassis_number}.")
            box = self.env["ufi.booking.container"].search([
                ("empty_in_date", "!=", False), ("returned_date", "=", False), ("yard_position", "=ilike", key),
                ("booking_id.state", "not in", ("done", "cancel", "shipped"))], limit=1)
            if box:
                raise ValidationError(f"Position {rec.slot} already holds container {box.name}.")
