from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    # Bookings that already have a B/L number count as issued (the "B/L issued" flag is new in 1.4).
    cr.execute("UPDATE ufi_booking SET bl_issued = TRUE WHERE bl_number IS NOT NULL AND bl_number != ''")
    # UFI staff without a chosen home page open the UFI Shipping main menu when they log in.
    env = api.Environment(cr, SUPERUSER_ID, {})
    env["res.users"]._ufi_default_operator()
    env["res.users"].with_context(active_test=False).search([])._ufi_set_home()
