from odoo import fields, models
from odoo.exceptions import UserError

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
    ufi_bl_terms = fields.Text("Terms printed on customer B/Ls",
                               help="Printed at the bottom of every B/L that UFI gives a customer.")

    def _ufi_setup_wip_accounts(self):
        """Fill the empty WIP settings: use UFI's codes when they exist, else create the accounts.
        Nothing that is already set is changed."""
        Account = self.env["account.account"]
        created = []
        for company in self:
            A = Account.with_company(company)
            dom = Account._check_company_domain(company)

            def find_or_make(code, name, account_type):
                acc = A.search([("code", "=", code), *dom], limit=1)
                if not acc:
                    acc = A.search([("name", "=ilike", name), *dom], limit=1)
                if not acc:
                    acc = A.create({"code": code, "name": name, "account_type": account_type,
                                    "company_ids": [(6, 0, company.ids)]})
                    created.append(f"{code} {name}")
                return acc

            vals = {}
            if not company.ufi_wip_account_id:
                vals["ufi_wip_account_id"] = find_or_make("149001", "Shipment costs in progress", "asset_current").id
            if not company.ufi_freight_cost_account_id:
                vals["ufi_freight_cost_account_id"] = find_or_make("500001", "Ocean freight cost",
                                                                   "expense_direct_cost").id
            if not company.ufi_unrecovered_account_id:
                vals["ufi_unrecovered_account_id"] = find_or_make("500007", "Dead freight and unused space",
                                                                  "expense_direct_cost").id
            if not company.ufi_accrued_cost_account_id:
                vals["ufi_accrued_cost_account_id"] = find_or_make("219001", "Accrued costs", "liability_current").id
            if not company.ufi_wip_journal_id:
                journal = self.env["account.journal"].search([("type", "=", "general"), *self.env["account.journal"]._check_company_domain(company)], limit=1)
                if not journal:
                    raise UserError("Create a Miscellaneous journal in Accounting first.")
                vals["ufi_wip_journal_id"] = journal.id
            if vals:
                company.write(vals)
        return created


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    ufi_wip_account_id = fields.Many2one(related="company_id.ufi_wip_account_id", readonly=False)
    ufi_freight_cost_account_id = fields.Many2one(related="company_id.ufi_freight_cost_account_id", readonly=False)
    ufi_unrecovered_account_id = fields.Many2one(related="company_id.ufi_unrecovered_account_id", readonly=False)
    ufi_accrued_cost_account_id = fields.Many2one(related="company_id.ufi_accrued_cost_account_id", readonly=False)
    ufi_wip_journal_id = fields.Many2one(related="company_id.ufi_wip_journal_id", readonly=False)
    ufi_parking_free_days = fields.Integer(related="company_id.ufi_parking_free_days", readonly=False)
    ufi_parking_rate = fields.Monetary(related="company_id.ufi_parking_rate", readonly=False)
    ufi_bl_terms = fields.Text(related="company_id.ufi_bl_terms", readonly=False)
    ufi_vanning_check_days = fields.Integer(related="company_id.ufi_vanning_check_days", readonly=False)
    ufi_licence_warning_days = fields.Integer(related="company_id.ufi_licence_warning_days", readonly=False)
    ufi_reinspection_fee_set = fields.Boolean(related="company_id.ufi_reinspection_fee_set", readonly=False)
    ufi_reinspection_fee = fields.Monetary(related="company_id.ufi_reinspection_fee", readonly=False)
    ufi_reinspection_price = fields.Monetary(related="company_id.ufi_reinspection_price", readonly=False)

    def action_ufi_setup_accounts(self):
        created = self.company_id._ufi_setup_wip_accounts()
        return {"type": "ir.actions.client", "tag": "display_notification", "params": {
            "title": "WIP accounts are set", "type": "success", "sticky": bool(created),
            "message": ("Created: " + ", ".join(created) + ". Rename or change them here if your chart uses other codes.")
            if created else "Existing accounts were linked. Change them here if needed.",
            "next": {"type": "ir.actions.client", "tag": "soft_reload"}}}
