"""Screen helpers: counters for the smart buttons at the top of the forms, the colours used by the
kanban boards and the actions behind each button. No business rule lives here."""
from odoo import api, fields, models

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

    def _compute_ui_counts(self):
        ids = self.ids
        trips = count_by(self.env, "ufi.trip.line", "vehicle_id", ids)
        stays = count_by(self.env, "ufi.yard.stay", "vehicle_id", ids)
        insp = count_by(self.env, "ufi.inspection", "vehicle_id", ids)
        reps = count_by(self.env, "ufi.repair", "vehicle_id", ids)
        charges = count_by(self.env, "ufi.charge", "vehicle_id", ids)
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
                      {"default_vehicle_id": self.id, "default_partner_id": self.partner_id.id})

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
        charges = count_by(self.env, "ufi.charge", "booking_id", self.ids)
        drayage = count_by(self.env, "ufi.trip", "booking_id", self.ids)
        can_moves = self.env["account.move"].has_access("read") and self.env["ufi.charge"].has_access("read")
        customers = count_by(self.env, "ufi.booking.customer", "booking_id", self.ids)
        for rec in self:
            rec.customer_count = customers.get(rec.id, 0)
            rec.charge_count = charges.get(rec.id, 0)
            rec.drayage_count = drayage.get(rec.id, 0)
            moves = rec._ui_moves() if can_moves else self.env["account.move"]
            rec.invoice_count = len(moves.filtered(lambda m: m.move_type in ("out_invoice", "out_refund")))
            rec.bill_count = len(moves.filtered(lambda m: m.move_type in ("in_invoice", "in_refund")))

    def _ui_moves(self):
        self.ensure_one()
        if not self.id:
            return self.env["account.move"]
        return self.charge_ids.invoice_id | self.move_line_ids.move_id

    def action_ui_cars(self):
        self.ensure_one()
        return window(f"Cars on {self.name}", "ufi.vehicle", [("booking_id", "=", self.id)],
                      {"default_booking_id": self.id}, views="list,kanban,form")

    def action_ui_charges(self):
        self.ensure_one()
        return window("Lines to invoice", "ufi.charge", [("booking_id", "=", self.id)],
                      {"default_booking_id": self.id})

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
        return window("Drayage", "ufi.trip", [("booking_id", "=", self.id)],
                      {"default_booking_id": self.id, "default_trip_type": "drayage"})


class UfiTripUi(models.Model):
    _inherit = "ufi.trip"

    state = fields.Selection(group_expand="_ui_expand_states")

    @api.model
    def _ui_expand_states(self, states, domain):
        return ["draft", "planned", "picked_up", "on_way", "delivered", "done"]

    type_color = fields.Integer(compute="_compute_type_color")
    is_late = fields.Boolean(compute="_compute_type_color", help="Still open after its planned end.")

    def _compute_type_color(self):
        now = fields.Datetime.now()
        for rec in self:
            rec.type_color = TRIP_COLORS.get(rec.trip_type, 0)
            rec.is_late = rec.state in ("planned", "picked_up", "on_way") and bool(rec.date_end) and rec.date_end < now


class UfiYardStayUi(models.Model):
    _inherit = "ufi.yard.stay"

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
