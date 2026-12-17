from odoo import api, fields, models
from odoo.exceptions import UserError


class UfiYardCheckin(models.TransientModel):
    """Gate check-in by chassis number (P2.3). Unexpected cars are flagged, duplicates are refused."""
    _name = "ufi.yard.checkin"
    _description = "Yard gate check-in"

    chassis_number = fields.Char(required=True)
    yard_id = fields.Many2one("ufi.yard", required=True, default=lambda self: self.env["ufi.yard"].search([], limit=1))
    zone_id = fields.Many2one("ufi.yard.zone", domain="[('yard_id', '=', yard_id)]")
    slot = fields.Char()
    condition_notes = fields.Text("Condition and damage")
    partner_id = fields.Many2one("res.partner", "Customer (only for a car not yet in the system)")
    make_id = fields.Many2one("ufi.car.make", "Make (new car)")
    model_id = fields.Many2one("ufi.car.model", "Model (new car)", domain="[('make_id', '=?', make_id)]")
    need_model = fields.Boolean(compute="_compute_found")
    found_id = fields.Many2one("ufi.vehicle", compute="_compute_found")
    found_status = fields.Selection([("none", "Type a chassis"), ("expected", "Expected"), ("known", "Known car"),
                                     ("in", "Already in yard"), ("new", "Not in the system")],
                                    compute="_compute_found")
    found_text = fields.Char(compute="_compute_found")

    @api.depends("chassis_number")
    def _compute_found(self):
        Vehicle = self.env["ufi.vehicle"]
        for rec in self:
            chassis = (rec.chassis_number or "").strip()
            car = Vehicle.search([("chassis_number", "=ilike", chassis)], limit=1) if chassis else Vehicle
            rec.found_id = car
            rec.need_model = bool(chassis) and not (car.make_id and car.model_id)
            if not chassis:
                rec.found_status, rec.found_text = "none", False
                continue
            if not car:
                rec.found_status = "new"
                rec.found_text = "This chassis is not in the system. Choose the customer and model below; operations will be told."
                continue
            what = " ".join(filter(None, [car.make_id.name, car.model_id.name, car.color])) or "Car"
            who = car.partner_id.name or ""
            if car.current_stay_id:
                rec.found_status = "in"
                rec.found_text = f"{what} of {who} is already in {car.current_stay_id.yard_id.name}. Do not check it in twice."
                continue
            stay = self.env["ufi.yard.stay"].search([("vehicle_id", "=", car.id), ("state", "=", "expected")], limit=1)
            if stay:
                rec.found_status = "expected"
                trip = f" by trip {stay.source_trip_id.name}" if stay.source_trip_id else ""
                rec.found_text = f"{what} of {who}: expected{trip}. Press Check in."
            else:
                rec.found_status = "known"
                rec.found_text = f"{what} of {who}: no arrival was planned, so it is marked as unexpected."

    @api.onchange("chassis_number")
    def _onchange_chassis_yard(self):
        stay = self.env["ufi.yard.stay"].search([("vehicle_id", "=", self.found_id.id), ("state", "=", "expected")],
                                                limit=1) if self.found_id else False
        if stay:
            self.yard_id = stay.yard_id
        if self.need_model and not self.model_id:
            self.model_id = self.env["ufi.vehicle"]._guess_model(self.chassis_number)

    @api.onchange("model_id")
    def _onchange_model_make(self):
        if self.model_id:
            self.make_id = self.model_id.make_id

    def action_check_in(self):
        chassis = (self.chassis_number or "").strip().upper()
        Vehicle = self.env["ufi.vehicle"]
        car = Vehicle.search([("chassis_number", "=ilike", chassis)], limit=1)
        unexpected = False
        if not car:
            if not self.partner_id or not self.model_id:
                raise UserError(f"Chassis {chassis} is not in the system. Choose the customer and model "
                                "to create it, and tell the operations team (unexpected car).")
            car = Vehicle.create({"chassis_number": chassis, "partner_id": self.partner_id.id,
                                  "make_id": self.model_id.make_id.id, "model_id": self.model_id.id})
            unexpected = True
        elif not (car.make_id and car.model_id):
            if not self.model_id:
                raise UserError(f"Choose the model of {chassis}, then press Check in.")
            car.write({"make_id": self.model_id.make_id.id, "model_id": self.model_id.id})
        if car.current_stay_id:
            raise UserError(f"Duplicate: car {chassis} is already checked in at {car.current_stay_id.yard_id.name}.")
        Stay = self.env["ufi.yard.stay"]
        stay = Stay.search([("vehicle_id", "=", car.id), ("state", "=", "expected")], limit=1)
        if not stay:
            unexpected = True
            stay = Stay.create({"vehicle_id": car.id, "yard_id": self.yard_id.id})
        stay.write({"yard_id": self.yard_id.id, "zone_id": self.zone_id.id, "unexpected": unexpected})
        stay.action_check_in(slot=self.slot, notes=self.condition_notes)
        if unexpected:
            car.message_post(body="Arrived at the yard UNEXPECTED (no trip or arrival was planned).")
        return {
            "type": "ir.actions.client", "tag": "display_notification",
            "params": {
                "title": "Unexpected car checked in" if unexpected else "Checked in",
                "message": f"{chassis} is in {self.yard_id.name} {self.slot or ''}",
                "type": "warning" if unexpected else "success", "sticky": unexpected,
                "next": {"type": "ir.actions.act_window_close"},
            },
        }
