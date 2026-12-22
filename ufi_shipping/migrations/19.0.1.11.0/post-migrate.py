from odoo import SUPERUSER_ID, api

from odoo.addons.ufi_shipping.models.car_names import guess_fuel


def migrate(cr, version):
    """1.11: mark the hybrid and electric cars that can be recognised by their chassis code. For containers that
    are already closed the declaration is past, so nobody is asked for it."""
    env = api.Environment(cr, SUPERUSER_ID, {"mail_notrack": True, "tracking_disable": True})
    for car in env["ufi.vehicle"].with_context(active_test=False).search([]):
        fuel = guess_fuel(car.chassis_number, car.model_id.name)
        if fuel != "normal":
            car.fuel_type = fuel
    env["ufi.booking"].search([("state", "in", ("shipped", "done")),
                               ("vehicle_ids.fuel_type", "in", ("hybrid", "electric"))]).hybrid_papers_sent = True
    # drayage trips whose container moves are all recorded were left open: close those that have nothing to bill
    env["ufi.trip"].search([("trip_type", "=", "drayage"), ("state", "not in", ("done", "cancel")),
                            ("customer_charge", "=", 0), ("empty_customer_charge", "=", 0)])._finish_when_moved()
