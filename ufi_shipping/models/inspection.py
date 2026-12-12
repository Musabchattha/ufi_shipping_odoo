from odoo import api, fields, models

from .master import is_positive_search


class UfiInspection(models.Model):
    _name = "ufi.inspection"
    _description = "Inspection"
    _inherit = ["mail.thread"]
    _order = "date desc, id desc"

    vehicle_id = fields.Many2one("ufi.vehicle", "Car", required=True, index=True, ondelete="cascade")
    chassis_number = fields.Char(related="vehicle_id.chassis_number", store=True)
    partner_id = fields.Many2one(related="vehicle_id.partner_id", store=True, string="Customer")
    inspection_company_id = fields.Many2one("res.partner", "Inspection company", required=True,
                                            domain=[("ufi_is_inspection_company", "=", True)])
    date = fields.Date(default=fields.Date.context_today)
    result = fields.Selection([("pending", "Pending"), ("passed", "Passed"), ("failed", "Failed")],
                              default="pending", required=True, tracking=True)
    notes = fields.Text()
    vendor_fee = fields.Monetary("Fee charged by inspection company", currency_field="currency_id")
    customer_price = fields.Monetary("Price to customer", currency_field="currency_id")
    charge_id = fields.Many2one("ufi.charge", "Line to invoice", readonly=True, copy=False)
    invoiced = fields.Boolean(compute="_compute_billing", search="_search_invoiced")
    vendor_billed = fields.Boolean(compute="_compute_billing", search="_search_vendor_billed",
                                   help="A posted vendor bill line for this car with an inspection product exists.")
    currency_id = fields.Many2one(related="vehicle_id.currency_id")

    def _bill_lines(self):
        return self.env["account.move.line"].search([
            ("ufi_vehicle_id", "in", self.vehicle_id.ids), ("parent_state", "=", "posted"),
            ("move_id.move_type", "in", ("in_invoice", "in_refund")),
            ("product_id.ufi_service_type", "=", "inspection")])

    def _compute_billing(self):
        billed = set(self._bill_lines().mapped("ufi_vehicle_id").ids) if self else set()
        for rec in self:
            rec.invoiced = rec.charge_id.state == "invoiced"
            rec.vendor_billed = rec.vehicle_id.id in billed

    def _search_invoiced(self, operator, value):
        positive = is_positive_search(operator, value)
        return [("charge_id.state", "=" if positive else "!=", "invoiced")]

    def _search_vendor_billed(self, operator, value):
        lines = self.env["account.move.line"].search([
            ("ufi_vehicle_id", "!=", False), ("parent_state", "=", "posted"),
            ("move_id.move_type", "in", ("in_invoice", "in_refund")),
            ("product_id.ufi_service_type", "=", "inspection")])
        positive = is_positive_search(operator, value)
        return [("vehicle_id", "in" if positive else "not in", lines.ufi_vehicle_id.ids)]

    def action_set_passed(self):
        self.write({"result": "passed"})
        self._create_charge()

    def action_set_failed(self):
        self.write({"result": "failed"})
        self._create_charge()
        for rec in self:
            rec.vehicle_id.message_post(body="Inspection FAILED. The car can still be shipped (flag only).")

    def _create_charge(self):
        for rec in self.filtered(lambda r: r.customer_price and not r.charge_id):
            rec.charge_id = self.env["ufi.charge"]._create_for(
                "inspection", rec.vehicle_id.partner_id, rec.customer_price, vehicle=rec.vehicle_id,
                name=f"Inspection {rec.inspection_company_id.name}")


class UfiRepair(models.Model):
    _name = "ufi.repair"
    _description = "Repair job"
    _inherit = ["mail.thread"]
    _order = "id desc"

    name = fields.Char("Work to do", required=True)
    vehicle_id = fields.Many2one("ufi.vehicle", "Car", required=True, index=True, ondelete="cascade")
    partner_id = fields.Many2one(related="vehicle_id.partner_id", store=True, string="Customer")
    workshop_id = fields.Many2one("res.partner", "Workshop")
    state = fields.Selection([("draft", "To do"), ("in_progress", "In progress"), ("done", "Done"),
                              ("cancel", "Cancelled")], default="draft", tracking=True, required=True)
    price = fields.Monetary("Price to customer", currency_field="currency_id",
                            help="The repair price is typed on the job (P1.2).")
    expected_cost = fields.Monetary("Expected cost (500003)", currency_field="currency_id")
    charge_id = fields.Many2one("ufi.charge", "Line to invoice", readonly=True, copy=False)
    currency_id = fields.Many2one(related="vehicle_id.currency_id")

    def action_start(self):
        self.write({"state": "in_progress"})

    def action_done(self):
        self.write({"state": "done"})
        for rec in self.filtered(lambda r: r.price and not r.charge_id):
            rec.charge_id = self.env["ufi.charge"]._create_for(
                "repair", rec.vehicle_id.partner_id, rec.price, vehicle=rec.vehicle_id, name=f"Repair: {rec.name}")

    def action_cancel(self):
        self.write({"state": "cancel"})
