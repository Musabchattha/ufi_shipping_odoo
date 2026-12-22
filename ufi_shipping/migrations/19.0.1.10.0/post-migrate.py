from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """1.10: the B/L of the shipping line becomes the master B/L; every customer gets a B/L of its own under it.
    A B/L that was already held or released gives customer B/Ls in the same state. Nobody is notified."""
    env = api.Environment(cr, SUPERUSER_ID, {"ufi_no_notify": True, "mail_notrack": True})
    House = env["ufi.house.bl"]
    masters = env["ufi.bl"].search([])
    # the old sample data had cars on a sailed container, with a B/L, that were never marked as loaded
    for car in env["ufi.vehicle"].search([("loaded", "=", False), ("bl_number", "!=", False),
                                          ("booking_id.state", "in", ("closed", "shipped", "done"))]):
        car.write({"loaded": True, "container_id": car.container_id.id or car.booking_id.container_ids[:1].id})
    # several old B/Ls could share a container, one per customer: those first
    for bl in masters.filtered(lambda b: b.state in ("issued", "released")).sorted(lambda b: not b.consignee_id):
        cars = bl._cars().filtered(lambda c: not c.house_bl_id)
        if bl.consignee_id:
            cars = cars.filtered(lambda c: c.partner_id == bl.consignee_id)
        for partner in cars.partner_id:
            house = House.create({
                "master_id": bl.id, "partner_id": partner.id, "state": bl.state, "issue_date": bl.issue_date,
                "release_date": bl.release_date, "released_early_by": bl.released_early_by.id,
                "notify_party": bl.notify_party or "Same as consignee"})
            cars.filtered(lambda c: c.partner_id == partner).write({"house_bl_id": house.id, "bl_number": house.name})
    # on the master the consignee is UFI's agent at destination, not a customer
    masters.filtered("consignee_id").write({"consignee_id": False})
