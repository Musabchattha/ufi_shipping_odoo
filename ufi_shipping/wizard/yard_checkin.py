from odoo import fields, models
from odoo.exceptions import UserError


class UfiYardCheckin(models.TransientModel):
    """Gate check-in by chassis number (P2.3). Unexpected cars are flagged, duplicates are refused."""
    _name = "ufi.yard.checkin"
    _description = "Yard gate check-in"

    chassis_number = fields.Char(required=True)
    yard_id = fields.Many2one("ufi.yard", required=True)
    zone_id = fields.Many2one("ufi.yard.zone", domain="[('yard_id', '=', yard_id)]")
    slot = fields.Char()
    condition_notes = fields.Text("Condition and damage")
    partner_id = fields.Many2one("res.partner", "Customer (only for a car not yet in the system)")
    make_id = fields.Many2one("ufi.car.make", "Make (new car)")
    model_id = fields.Many2one("ufi.car.model", "Model (new car)", domain="[('make_id', '=', make_id)]")

    def action_check_in(self):
        chassis = (self.chassis_number or "").strip().upper()
        Vehicle = self.env["ufi.vehicle"]
        car = Vehicle.search([("chassis_number", "=ilike", chassis)], limit=1)
        unexpected = False
        if not car:
            if not self.partner_id or not self.make_id or not self.model_id:
                raise UserError(f"Chassis {chassis} is not in the system. Choose the customer, make and model "
                                "to create it, and tell the operations team (unexpected car).")
            car = Vehicle.create({"chassis_number": chassis, "partner_id": self.partner_id.id,
                                  "make_id": self.make_id.id, "model_id": self.model_id.id})
            unexpected = True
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
