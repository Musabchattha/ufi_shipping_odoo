from odoo import api, fields, models
from odoo.exceptions import UserError


class UfiVanningScan(models.TransientModel):
    """Scan each chassis while loading. A car that is not on the vanning plan is refused (P2.6)."""
    _name = "ufi.vanning.scan"
    _description = "Vanning scan"

    booking_id = fields.Many2one("ufi.booking", required=True)
    chassis_number = fields.Char("Scan chassis number", required=True)
    loaded_count = fields.Integer(related="booking_id.loaded_count")
    car_count = fields.Integer(related="booking_id.car_count")
    container_count = fields.Integer(related="booking_id.container_count")
    container_id = fields.Many2one("ufi.booking.container", "Into container",
                                   domain="[('booking_id', '=', booking_id)]",
                                   help="The container this car goes into. Pick it when the booking has several.")

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        booking = self.env["ufi.booking"].browse(res.get("booking_id") or self.env.context.get("default_booking_id"))
        if booking and "container_id" in fields_list and not res.get("container_id"):
            last = self.env.context.get("ufi_last_container")
            box = booking.container_ids.filtered(lambda c: c.id == last and c.free_places > 0) \
                or booking.container_ids.filtered(lambda c: c.free_places > 0)
            res["container_id"] = box[:1].id
        return res

    def action_scan(self):
        chassis = (self.chassis_number or "").strip()
        car = self.booking_id.vehicle_ids.filtered(lambda v: v.chassis_number.upper() == chassis.upper())
        if not car:
            raise UserError(f"{chassis} is NOT on the vanning plan of {self.booking_id.name}. Do not load it.")
        if car.loaded:
            raise UserError(f"{chassis} is already scanned.")
        if car.state in ("new", "pickup"):
            raise UserError(f"{chassis} is not in the yard yet. Check it in at the gate first "
                            "(Cars & Parking > Gate check-in), then scan it.")
        box = self.container_id
        if not box and len(self.booking_id.container_ids) == 1:
            box = self.booking_id.container_ids
        if not box and len(self.booking_id.container_ids) > 1:
            raise UserError("Pick the container this car goes into.")
        if box and box.free_places <= 0:
            raise UserError(f"{box.name} is full. Pick another container.")
        car.write({"loaded": True, "loading_sequence": self.booking_id.loaded_count + 1, "container_id": box.id})
        if self.booking_id.state == "open":
            self.booking_id.state = "vanning"
        return {
            "type": "ir.actions.act_window", "res_model": self._name, "view_mode": "form", "target": "new",
            "name": f"Scan cars into {self.booking_id.name}",
            "context": {"default_booking_id": self.booking_id.id, "ufi_last_container": box.id},
        }
