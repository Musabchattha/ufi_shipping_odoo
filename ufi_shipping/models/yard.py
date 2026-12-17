from odoo import api, fields, models
from odoo.exceptions import UserError


class UfiYardStay(models.Model):
    """One visit of a car to a yard: expected arrival, check-in, parking clock, check-out (P2.3)."""
    _name = "ufi.yard.stay"
    _description = "Yard stay"
    _inherit = ["mail.thread"]
    _order = "checkin_date desc, id desc"

    vehicle_id = fields.Many2one("ufi.vehicle", "Car", required=True, index=True, ondelete="cascade")
    partner_id = fields.Many2one(related="vehicle_id.partner_id", store=True, string="Customer")
    chassis_number = fields.Char(related="vehicle_id.chassis_number")
    yard_id = fields.Many2one("ufi.yard", "Yard", required=True)
    zone_id = fields.Many2one("ufi.yard.zone", "Zone", domain="[('yard_id', '=', yard_id)]")
    slot = fields.Char("Slot")
    state = fields.Selection(
        [("expected", "Expected"), ("in", "In yard"), ("out", "Checked out"), ("cancel", "Cancelled")],
        default="expected", required=True, tracking=True, index=True, copy=False)
    expected_date = fields.Date("Expected on")
    source_trip_id = fields.Many2one("ufi.trip", "Arriving by trip")
    checkin_date = fields.Datetime("Checked in", tracking=True, copy=False)
    checkout_date = fields.Datetime("Checked out", tracking=True, copy=False)
    unexpected = fields.Boolean("Arrived unexpected", tracking=True)
    condition_notes = fields.Text("Condition at check-in")
    free_days = fields.Integer("Free days")
    daily_rate = fields.Monetary("Parking rate per day", currency_field="currency_id")
    days_parked = fields.Integer(compute="_compute_days")
    chargeable_days = fields.Integer(compute="_compute_days")
    parking_charge_id = fields.Many2one("ufi.charge", "Parking line to invoice", readonly=True, copy=False)
    currency_id = fields.Many2one(related="vehicle_id.currency_id")

    @api.depends("checkin_date", "checkout_date", "free_days")
    def _compute_days(self):
        now = fields.Datetime.now()
        for rec in self:
            if rec.checkin_date:
                end = rec.checkout_date or now
                rec.days_parked = max((end.date() - rec.checkin_date.date()).days, 0)
            else:
                rec.days_parked = 0
            rec.chargeable_days = max(rec.days_parked - rec.free_days, 0)

    def _set_parking_terms(self):
        for rec in self:
            free, rate = rec.vehicle_id.partner_id.ufi_get_parking_terms()
            rec.free_days = free
            rec.daily_rate = rate

    def action_check_in(self, slot=None, notes=None):
        for rec in self:
            if rec.state != "expected":
                raise UserError("Only expected cars can be checked in.")
            other = self.search([("vehicle_id", "=", rec.vehicle_id.id), ("state", "=", "in"), ("id", "!=", rec.id)])
            if other:
                raise UserError(f"Car {rec.vehicle_id.chassis_number} is already in {other[0].yard_id.name}.")
            vals = {"state": "in", "checkin_date": fields.Datetime.now()}
            if slot:
                vals["slot"] = slot
            if notes:
                vals["condition_notes"] = notes
            rec.write(vals)
            rec._set_parking_terms()
            rec.vehicle_id._advance_to("in_yard")
            # the car is here: other lines that still expect it (made twice, or by another trip) are closed
            self.search([("vehicle_id", "=", rec.vehicle_id.id), ("state", "=", "expected"),
                         ("id", "!=", rec.id)]).action_cancel()
            if rec.source_trip_id:
                rec.source_trip_id._check_arrived()

    def action_cancel(self):
        """The car is not coming (or the line was made twice)."""
        self.filtered(lambda s: s.state == "expected").write({"state": "cancel"})

    def action_check_out(self):
        for rec in self.filtered(lambda s: s.state == "in"):
            rec.write({"state": "out", "checkout_date": fields.Datetime.now()})
            rec._create_parking_charge()

    def _create_parking_charge(self):
        for rec in self:
            if rec.chargeable_days > 0 and rec.daily_rate and not rec.parking_charge_id:
                charge = self.env["ufi.charge"]._create_for(
                    "parking", rec.vehicle_id.partner_id, rec.daily_rate, vehicle=rec.vehicle_id,
                    qty=rec.chargeable_days,
                    name=f"Parking {rec.chargeable_days} days after {rec.free_days} free days")
                rec.parking_charge_id = charge
