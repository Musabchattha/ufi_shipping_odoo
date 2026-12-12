from odoo import fields, models

ACC = "account.account"


class ResCompany(models.Model):
    _inherit = "res.company"

    ufi_wip_account_id = fields.Many2one(ACC, "Shipment costs in progress (WIP)",
                                         help="Balance-sheet account where carrier costs of bookings made "
                                              "ahead wait until cars are loaded.")
    ufi_freight_cost_account_id = fields.Many2one(ACC, "Freight cost account (500001)")
    ufi_unrecovered_account_id = fields.Many2one(ACC, "Unused container space account",
                                                 help="To confirm: 500001 or 500007.")
    ufi_accrued_cost_account_id = fields.Many2one(ACC, "Accrued costs (liability)")
    ufi_wip_journal_id = fields.Many2one("account.journal", "Journal for WIP entries",
                                         domain=[("type", "=", "general")])
    ufi_parking_free_days = fields.Integer("Default parking free days", default=5)
    ufi_parking_rate = fields.Monetary("Default parking rate per day", currency_field="currency_id")
    ufi_vanning_check_days = fields.Integer("Warn when cut-off is within (days)", default=2)
    ufi_licence_warning_days = fields.Integer("Warn before licence / shaken expiry (days)", default=30)
    ufi_reinspection_fee_set = fields.Boolean("Own prices for re-inspections",
                                              help="Off: a re-inspection starts with the same fee and price as the failed one.")
    ufi_reinspection_fee = fields.Monetary("Re-inspection fee (inspection company)", currency_field="currency_id")
    ufi_reinspection_price = fields.Monetary("Re-inspection price to customer", currency_field="currency_id")


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    ufi_wip_account_id = fields.Many2one(related="company_id.ufi_wip_account_id", readonly=False)
    ufi_freight_cost_account_id = fields.Many2one(related="company_id.ufi_freight_cost_account_id", readonly=False)
    ufi_unrecovered_account_id = fields.Many2one(related="company_id.ufi_unrecovered_account_id", readonly=False)
    ufi_accrued_cost_account_id = fields.Many2one(related="company_id.ufi_accrued_cost_account_id", readonly=False)
    ufi_wip_journal_id = fields.Many2one(related="company_id.ufi_wip_journal_id", readonly=False)
    ufi_parking_free_days = fields.Integer(related="company_id.ufi_parking_free_days", readonly=False)
    ufi_parking_rate = fields.Monetary(related="company_id.ufi_parking_rate", readonly=False)
    ufi_vanning_check_days = fields.Integer(related="company_id.ufi_vanning_check_days", readonly=False)
    ufi_licence_warning_days = fields.Integer(related="company_id.ufi_licence_warning_days", readonly=False)
    ufi_reinspection_fee_set = fields.Boolean(related="company_id.ufi_reinspection_fee_set", readonly=False)
    ufi_reinspection_fee = fields.Monetary(related="company_id.ufi_reinspection_fee", readonly=False)
    ufi_reinspection_price = fields.Monetary(related="company_id.ufi_reinspection_price", readonly=False)
