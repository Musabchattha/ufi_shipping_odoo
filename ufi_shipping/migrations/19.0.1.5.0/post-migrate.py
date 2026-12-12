from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """1.5: a booking can hold several containers, and the B/L is its own record over containers.
    Every container booking gets one container line from its old container fields; its cars go in it.
    Every booking that already has an issued B/L number gets a B/L record with that container on it."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    Container = env["ufi.booking.container"]
    for booking in env["ufi.booking"].search([("booking_type", "=", "container"), ("container_ids", "=", False)]):
        box = Container.create({
            "booking_id": booking.id, "container_number": booking.container_number,
            "seal_number": booking.seal_number, "container_size": booking.container_size or "40",
            "max_cars": min(max(booking.max_cars or 7, 1), 7)})
        booking.vehicle_ids.filtered("loaded").write({"container_id": box.id})
    Bl = env["ufi.bl"]
    for bl in Bl.search([("container_ids", "=", False)]):
        # B/Ls made before containers had their own lines: link the containers of their bookings
        cr.execute("SELECT booking_id FROM ufi_bl_booking_rel WHERE bl_id = %s", [bl.id])
        bookings = env["ufi.booking"].browse([r[0] for r in cr.fetchall()])
        bl.container_ids = [(6, 0, bookings.container_ids.ids)]
    for booking in env["ufi.booking"].search([("bl_issued", "=", True), ("bl_number", "!=", False)]):
        if booking.bl_ids:
            continue
        boxes = booking.container_ids
        bl = Bl.search([("name", "=", booking.bl_number), ("company_id", "=", booking.company_id.id)], limit=1)
        if bl:
            bl.container_ids = [(4, c.id) for c in boxes]
            continue
        Bl.create({"name": booking.bl_number, "container_ids": [(6, 0, boxes.ids)], "company_id": booking.company_id.id,
                   "state": "released" if booking.bl_released else "issued",
                   "released_early_by": booking.bl_release_approved_by.id})
