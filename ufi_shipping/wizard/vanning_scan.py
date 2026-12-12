from odoo import fields, models
from odoo.exceptions import UserError


class UfiVanningScan(models.TransientModel):
    """Scan each chassis while loading. A car that is not on the vanning plan is refused (P2.6)."""
    _name = "ufi.vanning.scan"
    _description = "Vanning scan"

    booking_id = fields.Many2one("ufi.booking", required=True)
    chassis_number = fields.Char("Scan chassis number", required=True)
    loaded_count = fields.Integer(related="booking_id.loaded_count")
    car_count = fields.Integer(related="booking_id.car_count")

    def action_scan(self):
        chassis = (self.chassis_number or "").strip()
        car = self.booking_id.vehicle_ids.filtered(lambda v: v.chassis_number.upper() == chassis.upper())
        if not car:
            raise UserError(f"{chassis} is NOT on the vanning plan of {self.booking_id.name}. Do not load it.")
        if car.loaded:
            raise UserError(f"{chassis} is already scanned.")
        car.write({"loaded": True, "loading_sequence": self.booking_id.loaded_count + 1})
        if self.booking_id.state == "open":
            self.booking_id.state = "vanning"
        return {
            "type": "ir.actions.act_window", "res_model": self._name, "view_mode": "form", "target": "new",
            "context": {"default_booking_id": self.booking_id.id},
        }
