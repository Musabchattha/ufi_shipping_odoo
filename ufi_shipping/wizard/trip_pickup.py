from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError

from ..models.process import container_number_problem


class UfiTripPickup(models.TransientModel):
    """Drayage pickup: the container number is only known when the driver collects the empty container.
    One line per empty container on the trip; the number goes straight to the booking and Vanning."""
    _name = "ufi.trip.pickup"
    _description = "Record the pickup of empty containers"

    trip_id = fields.Many2one("ufi.trip", required=True, ondelete="cascade")
    line_ids = fields.One2many("ufi.trip.pickup.line", "wizard_id")

    def action_confirm(self):
        self.ensure_one()
        problems = []
        seen = {}
        for line in self.line_ids:
            number = line._clean()
            if not number:
                problems.append(f"{line.container_label}: type the container number from the container.")
                continue
            if number in seen:
                problems.append(f"{number} is typed for two containers ({seen[number]} and {line.container_label}).")
            seen[number] = line.container_label
            if line.problem and line.problem != "Format is correct" and not line.accept:
                problems.append(f"{number}: {line.problem.rstrip('.')}. Correct it, or tick 'Number is right' if it is "
                                "exactly what is written on the container.")
        if problems:
            raise UserError("\n".join(problems))
        for line in self.line_ids:
            number = line._clean()
            leg, box = line.leg_id.sudo(), line.leg_id.sudo().container_id
            leg.with_context(ufi_pickup_sync=True).container_number = number
            if box and box.container_number != number:
                box.container_number = number
            if leg.booking_id:
                leg.booking_id.message_post(body=Markup("Empty container picked up on %s: <b>%s</b>.") % (
                    self.trip_id.name, number))
        self.trip_id.with_context(ufi_pickup_recorded=True).action_picked_up()
        return {"type": "ir.actions.act_window_close"}


class UfiTripPickupLine(models.TransientModel):
    _name = "ufi.trip.pickup.line"
    _description = "Empty container picked up"

    wizard_id = fields.Many2one("ufi.trip.pickup", required=True, ondelete="cascade")
    leg_id = fields.Many2one("ufi.trip.leg", required=True, ondelete="cascade")
    container_label = fields.Char("Container", compute="_compute_labels")
    booking_label = fields.Char("Booking number", compute="_compute_labels")
    container_number = fields.Char("Container number")
    problem = fields.Char("Check", compute="_compute_problem")
    accept = fields.Boolean("Number is right", help="Tick when the number is exactly what is written on the "
                                                    "container, although the check digit does not match.")

    @api.depends("leg_id")
    def _compute_labels(self):
        for rec in self:
            leg = rec.leg_id.sudo()
            rec.container_label = leg.container_id.name or "Container"
            rec.booking_label = leg.booking_id.display_name or ""

    def _clean(self):
        return (self.container_number or "").replace(" ", "").replace("-", "").upper()

    @api.depends("container_number", "leg_id")
    def _compute_problem(self):
        for rec in self:
            number = rec._clean()
            problem = container_number_problem(number) if number else ""
            if number and not problem and rec.leg_id.container_id:
                twin = rec.leg_id.sudo().container_id._number_twin(number)
                if twin:
                    problem = f"already on {twin.booking_id.display_name}"
            rec.problem = problem or (number and "Format is correct") or False
