from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """1.13: customer portal. Strangers cannot make a login, and no Pay button until online payments are set up."""
    api.Environment(cr, SUPERUSER_ID, {})["account.move"]._ufi_portal_by_invitation()
