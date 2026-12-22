from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """1.7: the dates "empty in the yard" and "at the port" are kept per container, and every container move
    says which container it is. Fill both from what the booking and its drayage trips already know."""
    env = api.Environment(cr, SUPERUSER_ID, {"tracking_disable": True, "ufi_from_booking": True})
    for booking in env["ufi.booking"].search([("booking_type", "=", "container")]):
        boxes = booking.container_ids
        for leg_type, old, new in (("1_empty", "container_out_date", "empty_in_date"),
                                   ("2_loaded", "container_return_date", "returned_date")):
            left = boxes
            for leg in booking._drayage_legs(leg_type).sorted(lambda l: l.state != "done"):
                box = (left.filtered(lambda c: c.container_number and c.container_number == leg.container_number)
                       or left or boxes)[:1]
                leg.container_id = box
                left -= box
            if not booking[old]:
                continue
            if len(boxes) == 1 or booking.state in ("closed", "shipped", "done"):
                known = boxes
            else:  # still filling: only the containers whose move is recorded
                known = booking._drayage_legs(leg_type).filtered(lambda l: l.state == "done").container_id or boxes[:1]
            known.filtered(lambda c: not c[new]).write({new: booking[old]})
    for trip in env["ufi.trip"].search([("drayage_pattern", "=", "combined"), ("state", "=", "done")]):
        trip.empty_charged = bool(trip.charge_ids.filtered(lambda c: c.booking_id == trip.empty_booking_id))
