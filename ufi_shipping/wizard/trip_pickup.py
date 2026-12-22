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
        self.trip_id.leg_ids._check_container_open()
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
            if line.twin_label:
                problems.append(f"{number} is already on {line.twin_label}. One container cannot be on two bookings: "
                                "check the number on the container.")
            elif line.problem and line.problem != "Format is correct" and not line.accept:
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
    twin_label = fields.Char(compute="_compute_problem")
    accept = fields.Boolean("Number is right", help="Tick when the number is exactly what is written on the "
                                                    "container, although the check digit does not match. "
                                                    "A number already on another booking is always refused.")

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
            twin = rec.leg_id.sudo().container_id._number_twin(number) if number and rec.leg_id.container_id else False
            rec.twin_label = twin and twin.booking_id.display_name or False
            if twin:
                problem = f"Already on {twin.booking_id.display_name}"
            rec.problem = problem or (number and "Format is correct") or False


class UfiContainerRenumber(models.TransientModel):
    """Correct a container number typed wrong at pickup. The change is written in the booking's history."""
    _name = "ufi.container.renumber"
    _description = "Correct a container number"

    booking_id = fields.Many2one("ufi.booking", required=True, ondelete="cascade")
    container_id = fields.Many2one("ufi.booking.container", "Container", required=True, ondelete="cascade",
                                   domain="[('booking_id', '=', booking_id)]")
    old_number = fields.Char("Number now", related="container_id.container_number")
    new_number = fields.Char("Correct number", required=True)
    reason = fields.Char("Why", required=True, placeholder="e.g. typed wrong at pickup")
    problem = fields.Char("Check", compute="_compute_problem")
    twin_label = fields.Char(compute="_compute_problem")
    accept = fields.Boolean("Number is right", help="Tick when the number is exactly what is written on the "
                                                    "container, although the check digit does not match.")
    bl_names = fields.Char(compute="_compute_bl_names")
    bl_confirm = fields.Boolean("The shipping line will correct the B/L",
                                help="A B/L with the old number has been received. It must be corrected by the line.")

    def _clean(self):
        return (self.new_number or "").replace(" ", "").replace("-", "").upper()

    @api.depends("container_id")
    def _compute_bl_names(self):
        for rec in self:
            bls = rec.container_id.sudo().bl_ids.filtered(lambda b: b.state in ("issued", "released"))
            rec.bl_names = ", ".join(bls.mapped("name")) or False

    @api.depends("new_number", "container_id")
    def _compute_problem(self):
        for rec in self:
            number = rec._clean()
            problem = container_number_problem(number) if number else ""
            twin = rec.container_id.sudo()._number_twin(number) if number and rec.container_id else False
            rec.twin_label = twin and twin.booking_id.display_name or False
            if twin:
                problem = f"Already on {twin.booking_id.display_name}"
            rec.problem = problem or (number and "Format is correct") or False

    def action_confirm(self):
        self.ensure_one()
        box, number = self.container_id.sudo(), self._clean()
        old = box.container_number
        if not number:
            raise UserError("Type the correct container number.")
        if number == (old or "").replace(" ", "").replace("-", "").upper():
            raise UserError("This is the number the container already has.")
        if self.twin_label:
            raise UserError(f"{number} is already on {self.twin_label}. One container cannot be on two bookings.")
        if self.problem and self.problem != "Format is correct" and not self.accept:
            raise UserError(f"{number}: {self.problem.rstrip('.')}. Correct it, or tick 'Number is right' if it is "
                            "exactly what is written on the container.")
        if self.bl_names and not self.bl_confirm:
            raise UserError(f"B/L {self.bl_names} was received with {old}. Tick 'The shipping line will correct the "
                            "B/L' to change the number here, and ask the line for a corrected B/L.")
        box.container_number = number
        box.leg_ids.filtered(lambda l: (l.container_number or "") == (old or "")).with_context(
            ufi_pickup_sync=True).write({"container_number": number})
        note = Markup("Container number corrected by %s: <s>%s</s> → <b>%s</b>. Why: %s") % (
            self.env.user.name, old or "-", number, self.reason)
        if self.bl_names:
            note += Markup("<br/>B/L %s was received with the old number: ask the shipping line for a corrected B/L.") \
                % self.bl_names
        box.booking_id.message_post(body=note)
        for bl in box.bl_ids.filtered(lambda b: b.state in ("issued", "released")):
            bl.message_post(body=note)
        return {"type": "ir.actions.act_window_close"}
