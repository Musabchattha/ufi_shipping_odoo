from odoo import fields, models
from odoo.exceptions import UserError


class UfiChargeInvoiceWizard(models.TransientModel):
    """Collect waiting lines to invoice for a customer: by booking, by month, or everything (P1.4)."""
    _name = "ufi.charge.invoice.wizard"
    _description = "Create invoices from lines to invoice"

    partner_id = fields.Many2one("res.partner", "Customer")
    booking_id = fields.Many2one("ufi.booking", "Only this booking")
    date_to = fields.Date("Services finished up to", default=fields.Date.context_today)

    def action_create(self):
        domain = [("state", "=", "to_invoice")]
        if self.partner_id:
            domain.append(("partner_id", "=", self.partner_id.id))
        if self.booking_id:
            domain.append(("booking_id", "=", self.booking_id.id))
        if self.date_to:
            domain.append(("date", "<=", self.date_to))
        charges = self.env["ufi.charge"].search(domain)
        if not charges:
            raise UserError("There is nothing left to invoice for this choice.")
        return charges.action_create_invoices()
