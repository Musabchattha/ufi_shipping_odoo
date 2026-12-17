from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """1.12: arrivals that can no longer happen are taken off the Expected arrivals list: the car is already in a
    yard, or it is already loaded, sailed or closed."""
    env = api.Environment(cr, SUPERUSER_ID, {"mail_notrack": True, "tracking_disable": True})
    expected = env["ufi.yard.stay"].search([("state", "=", "expected")])
    expected.filtered(lambda s: s.vehicle_id.state not in ("new", "pickup", "in_yard", "ready")
                      or s.vehicle_id.yard_stay_ids.filtered(lambda o: o.state == "in")).action_cancel()
