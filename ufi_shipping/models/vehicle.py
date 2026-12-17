from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

JOURNEY = [
    ("new", "New request"),
    ("pickup", "Auction pickup"),
    ("in_yard", "In yard"),
    ("ready", "Ready for vanning"),
    ("vanned", "Vanned / at terminal"),
    ("customs", "Customs"),
    ("bl", "B/L"),
    ("payment", "Payment"),
    ("transit", "Transit"),
    ("closed", "Closed"),
]
JOURNEY_ORDER = [k for k, _ in JOURNEY]


class UfiVehicle(models.Model):
    """A customer's car. Cars belong to customers and are never products."""
    _name = "ufi.vehicle"
    _description = "Customer car"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "id desc"
    _rec_name = "chassis_number"

    chassis_number = fields.Char("Chassis number", required=True, tracking=True, index="trigram")
    partner_id = fields.Many2one("res.partner", "Customer", required=True, tracking=True, index=True)
    make_id = fields.Many2one("ufi.car.make", "Make", tracking=True)
    model_id = fields.Many2one("ufi.car.model", "Model", domain="[('make_id', '=?', make_id)]", tracking=True)
    year = fields.Integer("Year")
    color = fields.Char("Colour")
    lot_number = fields.Char("Auction lot number")
    auction_house_id = fields.Many2one("res.partner", "Auction house", domain=[("ufi_is_auction_house", "=", True)])
    purchase_status = fields.Selection(
        [("to_order", "To order"), ("bought", "Bought"), ("registered", "Registered"),
         ("deregistered", "Export deregistered"), ("downgraded", "Downgraded")],
        default="to_order", tracking=True,
        help="Purchase and registration status. A field, not a second board (P3.1).")
    state = fields.Selection(JOURNEY, "Journey stage", default="new", required=True, tracking=True,
                             group_expand="_expand_states", index=True)
    shipping_method = fields.Selection([("container", "Container"), ("roro", "RoRo")], default="container")
    destination_port_id = fields.Many2one("ufi.port", "Destination port", tracking=True)
    export_papers_ready = fields.Boolean("Export papers ready", tracking=True)
    export_cancel_done = fields.Boolean("Export cancellation done", tracking=True)

    # yard
    yard_stay_ids = fields.One2many("ufi.yard.stay", "vehicle_id", "Yard stays")
    current_stay_id = fields.Many2one("ufi.yard.stay", compute="_compute_current_stay", store=True)
    yard_id = fields.Many2one(related="current_stay_id.yard_id", string="Yard", store=True)
    yard_slot = fields.Char(related="current_stay_id.slot", string="Slot")
    checkin_date = fields.Datetime(related="current_stay_id.checkin_date", store=True, string="In yard since")

    # inspection and repair
    inspection_ids = fields.One2many("ufi.inspection", "vehicle_id", "Inspections")
    inspection_result = fields.Selection(
        [("none", "Not inspected"), ("passed", "Passed"), ("failed", "Failed")],
        compute="_compute_inspection_result", store=True)
    inspection_failed = fields.Boolean(compute="_compute_inspection_result", store=True,
                                       help="A failed inspection does NOT block shipping. It is a flag only.")
    repair_ids = fields.One2many("ufi.repair", "vehicle_id", "Repairs")
    repair_open = fields.Boolean(compute="_compute_repair_open", store=True)

    # shipping
    booking_id = fields.Many2one("ufi.booking", "Booking", tracking=True, index=True)
    container_number = fields.Char(related="booking_id.container_number", store=True)
    loaded = fields.Boolean("Loaded (scanned)", tracking=True, copy=False)
    loading_sequence = fields.Integer("Loading order")
    terminal_receipt = fields.Char("RoRo terminal receipt")
    bl_number = fields.Char("B/L number", tracking=True, help="The B/L UFI gives this customer.")
    house_bl_id = fields.Many2one("ufi.house.bl", "Customer B/L", copy=False, index=True, ondelete="set null")
    master_bl_id = fields.Many2one(related="house_bl_id.master_id", string="Master B/L")
    weight_kg = fields.Float("Weight (kg)", digits=(10, 0), help="Printed on the customer's B/L when filled.")
    volume_m3 = fields.Float("Volume (m3)", digits=(10, 3), help="Printed on the customer's B/L when filled.")
    waiting_days = fields.Integer(compute="_compute_waiting_days", help="Days since check-in to the yard.")

    trip_line_ids = fields.One2many("ufi.trip.line", "vehicle_id", "Trips")
    charge_ids = fields.One2many("ufi.charge", "vehicle_id", "Lines to invoice")
    move_line_ids = fields.One2many("account.move.line", "ufi_vehicle_id", "Invoice and bill lines")
    complaint_ids = fields.One2many("ufi.complaint", "vehicle_id", "Complaints")
    revenue = fields.Monetary(compute="_compute_profit", currency_field="currency_id")
    cost = fields.Monetary(compute="_compute_profit", currency_field="currency_id")
    profit = fields.Monetary(compute="_compute_profit", currency_field="currency_id")
    currency_id = fields.Many2one(related="company_id.currency_id")
    company_id = fields.Many2one("res.company", default=lambda self: self.env.company, required=True)
    active = fields.Boolean(default=True)
    color_index = fields.Integer("Color")

    _chassis_uniq = models.Constraint("UNIQUE(chassis_number, company_id)",
                                      "A car with this chassis number already exists.")

    @api.constrains("booking_id", "partner_id")
    def _check_booking(self):
        self.booking_id._check_vehicles()

    @api.constrains("house_bl_id", "partner_id")
    def _check_house_bl(self):
        for rec in self.filtered("house_bl_id"):
            if rec.partner_id != rec.house_bl_id.partner_id:
                raise ValidationError(f"Car {rec.chassis_number} belongs to {rec.partner_id.name}, but B/L "
                                      f"{rec.house_bl_id.name} is for {rec.house_bl_id.partner_id.name}.")
            if rec not in rec.house_bl_id.master_id._cars():
                raise ValidationError(f"Car {rec.chassis_number} is not loaded in a container of master B/L "
                                      f"{rec.house_bl_id.master_id.name}.")

    @api.model
    def _expand_states(self, states, domain):
        return JOURNEY_ORDER

    @api.depends("yard_stay_ids.state")
    def _compute_current_stay(self):
        for rec in self:
            rec.current_stay_id = rec.yard_stay_ids.filtered(lambda s: s.state == "in")[:1]

    @api.depends("inspection_ids.result", "inspection_ids.date", "inspection_ids.attempt")
    def _compute_inspection_result(self):
        # The latest attempt decides: a passed re-inspection clears the failed flag.
        for rec in self:
            done = rec.inspection_ids.filtered(lambda i: i.result in ("passed", "failed")).sorted(
                lambda i: (i.date or fields.Date.today(), i.attempt, i.id))
            rec.inspection_result = done[-1:].result if done else "none"
            rec.inspection_failed = rec.inspection_result == "failed"

    @api.depends("repair_ids.state")
    def _compute_repair_open(self):
        for rec in self:
            rec.repair_open = any(r.state in ("draft", "in_progress") for r in rec.repair_ids)

    def _compute_waiting_days(self):
        now = fields.Datetime.now()
        for rec in self:
            rec.waiting_days = (now - rec.checkin_date).days if rec.checkin_date else 0

    def _compute_profit(self):
        data = {}
        if self.ids:
            for veh, rev, cost in self.env["ufi.profit.report"]._read_group(
                    [("vehicle_id", "in", self.ids)], ["vehicle_id"], ["revenue:sum", "cost:sum"]):
                data[veh.id] = (rev, cost)
        for rec in self:
            rec.revenue, rec.cost = data.get(rec.id, (0.0, 0.0))
            rec.profit = rec.revenue - rec.cost

    @api.model
    def _search_display_name(self, operator, value):
        if operator in ("ilike", "like", "=", "=ilike") and value:
            return ["|", "|", ("chassis_number", operator, value), ("lot_number", operator, value),
                    ("partner_id.name", operator, value)]
        return super()._search_display_name(operator, value)

    # ------------------------------------------------------------------
    # Journey: the stage moves by itself, forward only.
    # ------------------------------------------------------------------
    def _advance_to(self, state):
        target = JOURNEY_ORDER.index(state)
        for rec in self:
            if JOURNEY_ORDER.index(rec.state) < target:
                rec.state = state

    def write(self, vals):
        if "make_id" in vals or "model_id" in vals or "state" in vals:
            res = super().write(vals)
            self._check_make_model()
            return res
        return super().write(vals)

    def _check_make_model(self):
        for rec in self:
            if rec.model_id.make_id and not rec.make_id:
                rec.make_id = rec.model_id.make_id  # the model says the make
            if rec.state != "new" and (not rec.make_id or not rec.model_id):
                raise UserError(f"Car {rec.chassis_number}: pick the make and model first, then the car can move on.")

    @api.model
    def _guess_model(self, chassis):
        """The model of the last car with the same chassis code (NZE161-... is always a Corolla Fielder)."""
        code = (chassis or "").strip().upper().rpartition("-")[0]
        if len(code) < 2:
            return self.env["ufi.car.model"]
        return self.search([("chassis_number", "=ilike", f"{code}-%"), ("model_id", "!=", False)],
                           order="id desc", limit=1).model_id

    @api.onchange("chassis_number")
    def _onchange_chassis_model(self):
        if self.chassis_number and not self.model_id and not self.make_id:
            self.model_id = self._guess_model(self.chassis_number)
            self.make_id = self.model_id.make_id

    @api.onchange("model_id")
    def _onchange_model_make(self):
        if self.model_id:
            self.make_id = self.model_id.make_id

    @api.onchange("make_id")
    def _onchange_make_model(self):
        if self.make_id and self.model_id.make_id != self.make_id:
            self.model_id = False

    def action_papers_ready(self):
        """Export papers ready: a car already in the yard is ready for vanning at once (one press)."""
        self.write({"export_papers_ready": True})
        self.filtered(lambda v: v.state == "in_yard")._advance_to("ready")

    def action_mark_ready(self):
        for rec in self:
            if rec.state != "in_yard":
                raise UserError(f"Car {rec.chassis_number} must be in the yard to be ready for vanning.")
            if rec.shipping_method == "container" and not rec.export_papers_ready:
                raise UserError(f"Car {rec.chassis_number}: export papers are not ready.")
        self._advance_to("ready")

    def action_export_cancel_done(self):
        self.write({"export_cancel_done": True})
        self._advance_to("customs")

    def action_close(self):
        self._advance_to("closed")
        self.yard_stay_ids.action_cancel()  # nobody waits at the gate for a car that has arrived abroad

    def action_open_journey(self):
        """Full history of the car (P2.9): pickup, yard, inspection, vanning, B/L, invoice, payment."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window", "res_model": "ufi.vehicle", "res_id": self.id,
            "view_mode": "form", "target": "current",
        }

    def action_open_move_lines(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window", "name": "Invoices and bills", "res_model": "account.move.line",
            "view_mode": "list", "domain": [("ufi_vehicle_id", "=", self.id), ("parent_state", "=", "posted")],
        }
