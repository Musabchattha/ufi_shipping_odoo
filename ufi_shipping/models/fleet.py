from datetime import timedelta

from odoo import api, fields, models


class UfiFleetUnit(models.Model):
    _name = "ufi.fleet.unit"
    _description = "Truck, tractor head or trailer"
    _inherit = ["mail.thread"]
    _order = "unit_type, code"
    _rec_name = "code"

    code = fields.Char(required=True, tracking=True, help="TK-03, TH-02, TL-05 ...")
    unit_type = fields.Selection(
        [("rigid", "Rigid truck"), ("head", "Tractor head"), ("trailer", "Trailer")],
        required=True, default="rigid", tracking=True)
    trailer_type = fields.Selection(
        [("car_carrier", "Car carrier"), ("flatbed", "Flatbed"), ("chassis", "Container chassis")],
        help="Body type for rigid trucks and trailers.")
    capacity_cars = fields.Integer("Capacity (cars)")
    capacity_container = fields.Selection([("20", "20ft"), ("40", "40ft"), ("2x20", "2 x 20ft")], "Container capacity")
    plate = fields.Char("Plate number")
    shaken_expiry = fields.Date("Shaken expiry", tracking=True)
    insurance_expiry = fields.Date("Insurance expiry", tracking=True)
    expiry_state = fields.Selection(
        [("ok", "OK"), ("soon", "Expiring soon"), ("expired", "Expired")], compute="_compute_expiry_state")
    analytic_note = fields.Char("Notes")
    active = fields.Boolean(default=True)
    company_id = fields.Many2one("res.company", default=lambda self: self.env.company)
    trip_count = fields.Integer(compute="_compute_trip_count")

    _code_uniq = models.Constraint("UNIQUE(code, company_id)", "This code is already used.")

    def _compute_expiry_state(self):
        today = fields.Date.context_today(self)
        for rec in self:
            limit = today + timedelta(days=rec.company_id.ufi_licence_warning_days or 30)
            dates = [d for d in (rec.shaken_expiry, rec.insurance_expiry) if d]
            if any(d < today for d in dates):
                rec.expiry_state = "expired"
            elif any(d <= limit for d in dates):
                rec.expiry_state = "soon"
            else:
                rec.expiry_state = "ok"

    def _is_expired(self, on_date):
        self.ensure_one()
        return any(d and d < on_date for d in (self.shaken_expiry, self.insurance_expiry))

    def _trip_domain(self):
        return ["|", "|", ("truck_id", "in", self.ids), ("head_id", "in", self.ids), ("trailer_id", "in", self.ids)]

    def _compute_trip_count(self):
        Trip = self.env["ufi.trip"]
        for rec in self:
            rec.trip_count = Trip.search_count(rec._trip_domain())

    def action_open_trips(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window", "name": "Trips", "res_model": "ufi.trip",
            "view_mode": "list,form", "domain": self._trip_domain(),
        }


class UfiDriver(models.Model):
    _name = "ufi.driver"
    _description = "Driver"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "code"

    code = fields.Char(readonly=True, copy=False, default="New", help="Automatic: DRV-001 ...")
    name = fields.Char(required=True, tracking=True)
    phone = fields.Char()
    licence_number = fields.Char("Licence number")
    licence_class = fields.Char("Licence class")
    licence_expiry = fields.Date("Licence expiry", tracking=True)
    driver_type = fields.Selection([("in_house", "In-house"), ("vendor", "Vendor")], default="in_house", required=True)
    vendor_id = fields.Many2one("res.partner", "Vendor company")
    employee_id = fields.Many2one("hr.employee", "Employee (for payroll)")
    user_id = fields.Many2one("res.users", "User (phone login)",
                              help="The driver sees only his own trips when he logs in.")
    usual_truck_id = fields.Many2one("ufi.fleet.unit", "Usual truck / head")
    active = fields.Boolean(default=True)
    licence_state = fields.Selection(
        [("ok", "OK"), ("soon", "Expiring soon"), ("expired", "Expired")], compute="_compute_licence_state")
    trip_ids = fields.One2many("ufi.trip", "driver_id", "Trips")
    trip_count = fields.Integer(compute="_compute_trip_count")
    company_id = fields.Many2one("res.company", default=lambda self: self.env.company)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("code", "New") == "New":
                vals["code"] = self.env["ir.sequence"].next_by_code("ufi.driver") or "New"
        return super().create(vals_list)

    @api.depends("code", "name")
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = f"[{rec.code}] {rec.name}" if rec.code and rec.code != "New" else rec.name

    @api.model
    def _search_display_name(self, operator, value):
        if operator in ("ilike", "like", "=", "=ilike") and value:
            return ["|", ("code", operator, value), ("name", operator, value)]
        return super()._search_display_name(operator, value)

    def _compute_licence_state(self):
        today = fields.Date.context_today(self)
        for rec in self:
            limit = today + timedelta(days=rec.company_id.ufi_licence_warning_days or 30)
            if rec.licence_expiry and rec.licence_expiry < today:
                rec.licence_state = "expired"
            elif rec.licence_expiry and rec.licence_expiry <= limit:
                rec.licence_state = "soon"
            else:
                rec.licence_state = "ok"

    def _compute_trip_count(self):
        data = self.env["ufi.trip"]._read_group([("driver_id", "in", self.ids)], ["driver_id"], ["__count"])
        counts = {d.id: c for d, c in data}
        for rec in self:
            rec.trip_count = counts.get(rec.id, 0)

    def action_open_trips(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window", "name": "Trip history", "res_model": "ufi.trip",
            "view_mode": "list,form", "domain": [("driver_id", "=", self.id)],
            "context": {"default_driver_id": self.id},
        }

    @api.model
    def _cron_expiry_warnings(self):
        """Create a to-do for the responsible user when a licence or shaken/insurance expires soon."""
        todo = self.env.ref("mail.mail_activity_data_todo", raise_if_not_found=False)
        if not todo:
            return
        for driver in self.search([("licence_expiry", "!=", False)]):
            if driver.licence_state != "ok" and not driver.activity_ids:
                driver.activity_schedule(
                    "mail.mail_activity_data_todo", date_deadline=driver.licence_expiry,
                    summary=f"Driving licence of {driver.name} expires on {driver.licence_expiry}")
        for unit in self.env["ufi.fleet.unit"].search([]):
            if unit.expiry_state != "ok":
                unit.message_post(body=f"Shaken or insurance of {unit.code} is expiring or expired.")
