from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """1.8: ports get their country from the port code; bookings and containers then take it over."""
    env = api.Environment(cr, SUPERUSER_ID, {"tracking_disable": True})
    env["ufi.port"].with_context(active_test=False).search([])._fill_country()
