from odoo import api, fields, models
from odoo.exceptions import UserError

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
                                            domain=[("ufi_is_inspection_company", "=", True)],
                                            default=lambda self: self._default_inspection_company())
    date = fields.Date(default=fields.Date.context_today)
    result = fields.Selection([("pending", "Pending"), ("passed", "Passed"), ("failed", "Failed")],
                              default="pending", required=True, tracking=True, group_expand="_expand_results")
    notes = fields.Text()
    vendor_fee = fields.Monetary("Fee charged by inspection company", currency_field="currency_id",
                                 default=lambda self: self.env["ufi.charge"]._usual_price("inspection", "standard_price"))
    customer_price = fields.Monetary("Price to customer", currency_field="currency_id",
                                     default=lambda self: self.env["ufi.charge"]._usual_price("inspection"))
    charge_id = fields.Many2one("ufi.charge", "Line to invoice", readonly=True, copy=False)
    invoiced = fields.Boolean(compute="_compute_billing", search="_search_invoiced")
    vendor_billed = fields.Boolean(compute="_compute_billing", search="_search_vendor_billed",
                                   help="A posted vendor bill line for this car with an inspection product exists.")
    currency_id = fields.Many2one(related="vehicle_id.currency_id")

    # re-inspection: a failed car is fixed, then inspected again; every attempt is kept
    previous_id = fields.Many2one("ufi.inspection", "Re-inspection of", copy=False, index=True,
                                  domain="[('vehicle_id', '=', vehicle_id), ('result', '=', 'failed')]",
                                  help="The failed inspection this one checks again.")
    reinspection_ids = fields.One2many("ufi.inspection", "previous_id", "Re-inspections")
    attempt = fields.Integer(compute="_compute_attempt", store=True, recursive=True,
                             help="1 = first inspection, 2 = first re-inspection, and so on.")
    is_reinspection = fields.Boolean(compute="_compute_attempt", store=True, recursive=True)
    repair_ids = fields.One2many("ufi.repair", "inspection_id", "Repairs for this failure")
    repair_open = fields.Boolean(compute="_compute_follow_up")
    follow_up = fields.Selection([("none", "Nothing to do"), ("repair", "Fix the car"),
                                  ("repairing", "Repair in progress"), ("reinspect", "Book the re-inspection"), ("booked", "Re-inspection booked")],
                                 compute="_compute_follow_up", string="After a failure")
    history_ids = fields.One2many(related="vehicle_id.inspection_ids", string="All inspections of this car")

    @api.model
    def _expand_results(self, values, domain):
        """Columns in working order, also when empty."""
        return ["pending", "failed", "passed"]

    @api.depends("previous_id", "previous_id.attempt")
    def _compute_attempt(self):
        for rec in self:
            rec.attempt = (rec.previous_id.attempt or 1) + 1 if rec.previous_id else 1
            rec.is_reinspection = bool(rec.previous_id)

    @api.depends("result", "repair_ids.state", "reinspection_ids")
    def _compute_follow_up(self):
        for rec in self:
            rec.repair_open = any(r.state in ("draft", "in_progress") for r in rec.repair_ids)
            if rec.result != "failed":
                rec.follow_up = "none"
            elif rec.reinspection_ids:
                rec.follow_up = "booked"
            elif rec.repair_open:
                rec.follow_up = "repairing"
            elif not rec.repair_ids:
                rec.follow_up = "repair"
            else:
                rec.follow_up = "reinspect"

    @api.model
    def _default_inspection_company(self):
        """The company used last, or the only one there is."""
        last = self.search([], order="id desc", limit=1).inspection_company_id
        if last:
            return last
        found = self.env["res.partner"].search([("ufi_is_inspection_company", "=", True)], limit=2)
        return found if len(found) == 1 else False

    @api.depends("attempt", "chassis_number")
    def _compute_display_name(self):
        for rec in self:
            label = "Inspection" if rec.attempt <= 1 else f"Re-inspection {rec.attempt - 1}"
            rec.display_name = f"{label} · {rec.chassis_number or ''}".strip(" ·")

    def _form(self, model, rec_id, name):
        return {"type": "ir.actions.act_window", "name": name, "res_model": model, "res_id": rec_id,
                "views": [[False, "form"]], "target": "current"}

    def action_open_repairs(self):
        self.ensure_one()
        if len(self.repair_ids) == 1:
            return self._form("ufi.repair", self.repair_ids.id, "Repair job")
        return {"type": "ir.actions.act_window", "name": "Repairs", "res_model": "ufi.repair",
                "domain": [("inspection_id", "=", self.id)], "views": [[False, "list"], [False, "form"]],
                "context": {"default_inspection_id": self.id, "default_vehicle_id": self.vehicle_id.id}}

    def action_send_to_repair(self):
        """Open a repair job for the faults found, linked to this failed inspection."""
        self.ensure_one()
        repair = self.env["ufi.repair"].create({
            "vehicle_id": self.vehicle_id.id, "inspection_id": self.id,
            "name": (self.notes or "Fix the faults found at inspection").strip()[:120]})
        return self._form("ufi.repair", repair.id, "Repair job")

    def action_reinspect(self):
        """Book the next attempt: a new inspection linked to this failed one. Its fee and price start
        from this one and can be changed (a re-inspection can cost less, or be free)."""
        self.ensure_one()
        if self.result != "failed":
            raise UserError("Only a failed inspection needs a re-inspection.")
        if self.reinspection_ids:
            return self._form("ufi.inspection", self.reinspection_ids[-1].id, "Re-inspection")
        company = self.vehicle_id.company_id or self.env.company
        fee = company.ufi_reinspection_fee if company.ufi_reinspection_fee_set else self.vendor_fee
        price = company.ufi_reinspection_price if company.ufi_reinspection_fee_set else self.customer_price
        new = self.create({
            "vehicle_id": self.vehicle_id.id, "inspection_company_id": self.inspection_company_id.id,
            "previous_id": self.id, "vendor_fee": fee, "customer_price": price})
        self.vehicle_id.message_post(body=f"Re-inspection booked (attempt {new.attempt}).")
        return self._form("ufi.inspection", new.id, "Re-inspection")

    def _bill_lines(self):
        return self.env["account.move.line"].sudo().search([
            ("ufi_vehicle_id", "in", self.vehicle_id.ids), ("parent_state", "=", "posted"),
            ("move_id.move_type", "in", ("in_invoice", "in_refund")),
            ("product_id.ufi_service_type", "=", "inspection")])

    def _compute_billing(self):
        billed = set(self._bill_lines().mapped("ufi_vehicle_id").ids) if self else set()
        for rec in self:
            rec.invoiced = rec.charge_id.sudo().state == "invoiced"
            rec.vendor_billed = rec.vehicle_id.id in billed

    def _search_invoiced(self, operator, value):
        positive = is_positive_search(operator, value)
        return [("charge_id.state", "=" if positive else "!=", "invoiced")]

    def _search_vendor_billed(self, operator, value):
        lines = self.env["account.move.line"].sudo().search([
            ("ufi_vehicle_id", "!=", False), ("parent_state", "=", "posted"),
            ("move_id.move_type", "in", ("in_invoice", "in_refund")),
            ("product_id.ufi_service_type", "=", "inspection")])
        positive = is_positive_search(operator, value)
        return [("vehicle_id", "in" if positive else "not in", lines.ufi_vehicle_id.ids)]

    def action_set_passed(self):
        self.write({"result": "passed"})
        self._create_charge()
        for rec in self.filtered("previous_id"):
            rec.vehicle_id.message_post(body=f"Re-inspection PASSED (attempt {rec.attempt}). The failed flag is cleared.")

    def action_set_failed(self):
        self.write({"result": "failed"})
        self._create_charge()
        for rec in self:
            rec.vehicle_id.message_post(
                body=f"Inspection FAILED (attempt {rec.attempt}). Fix the car, then book a re-inspection. "
                     "The car can still be shipped (flag only).")

    def _create_charge(self):
        for rec in self.filtered(lambda r: r.customer_price and not r.charge_id):
            rec.charge_id = self.env["ufi.charge"]._create_for(
                "inspection", rec.vehicle_id.partner_id, rec.customer_price, vehicle=rec.vehicle_id,
                name=f"{'Re-inspection' if rec.previous_id else 'Inspection'} {rec.inspection_company_id.name}"
                     + (f" (attempt {rec.attempt})" if rec.previous_id else ""))


class UfiRepair(models.Model):
    _name = "ufi.repair"
    _description = "Repair job"
    _inherit = ["mail.thread"]
    _order = "id desc"

    name = fields.Char("Work to do", required=True)
    vehicle_id = fields.Many2one("ufi.vehicle", "Car", required=True, index=True, ondelete="cascade")
    partner_id = fields.Many2one(related="vehicle_id.partner_id", store=True, string="Customer")
    workshop_id = fields.Many2one("res.partner", "Workshop")
    inspection_id = fields.Many2one("ufi.inspection", "Failed inspection", index=True, copy=False,
                                    domain="[('vehicle_id', '=', vehicle_id), ('result', '=', 'failed')]",
                                    help="The failed inspection this repair fixes. When the repair is done, "
                                         "book the re-inspection from here.")
    reinspection_due = fields.Boolean(compute="_compute_reinspection_due")
    state = fields.Selection([("draft", "To do"), ("in_progress", "In progress"), ("done", "Done"),
                              ("cancel", "Cancelled")], default="draft", tracking=True, required=True,
                             group_expand="_expand_states")
    price = fields.Monetary("Price to customer", currency_field="currency_id",
                            help="The repair price is typed on the job.")
    expected_cost = fields.Monetary("Expected cost (500003)", currency_field="currency_id")
    charge_id = fields.Many2one("ufi.charge", "Line to invoice", readonly=True, copy=False)
    currency_id = fields.Many2one(related="vehicle_id.currency_id")

    @api.model
    def _expand_states(self, values, domain):
        """Columns in working order, also when empty."""
        return ["draft", "in_progress", "done"]

    @api.depends("state", "inspection_id.follow_up")
    def _compute_reinspection_due(self):
        for rec in self:
            rec.reinspection_due = rec.state == "done" and rec.inspection_id.follow_up == "reinspect"

    def action_reinspect(self):
        self.ensure_one()
        return self.inspection_id.action_reinspect()

    def action_start(self):
        self.write({"state": "in_progress"})

    def action_done(self):
        self.write({"state": "done"})
        for rec in self.filtered(lambda r: r.price and not r.charge_id):
            rec.charge_id = self.env["ufi.charge"]._create_for(
                "repair", rec.vehicle_id.partner_id, rec.price, vehicle=rec.vehicle_id, name=f"Repair: {rec.name}")
        for rec in self.filtered(lambda r: r.inspection_id.follow_up == "reinspect"):
            rec.vehicle_id.message_post(body="Repair done. Next: book the re-inspection.")

    def action_cancel(self):
        self.write({"state": "cancel"})


class UfiVehicleInspection(models.Model):
    _inherit = "ufi.vehicle"

    last_failed_inspection_id = fields.Many2one("ufi.inspection", compute="_compute_inspection_follow_up", compute_sudo=True)
    inspection_follow_up = fields.Selection(
        [("none", "Nothing to do"), ("repair", "Fix the car"), ("repairing", "Repair in progress"),
         ("reinspect", "Book the re-inspection"),
         ("booked", "Re-inspection booked")], compute="_compute_inspection_follow_up", compute_sudo=True,
        string="After the failed inspection")
    inspection_attempts = fields.Integer(compute="_compute_inspection_follow_up", compute_sudo=True,
                                         help="Highest attempt number: 2 or more means re-inspected.")

    @api.depends("inspection_failed", "inspection_ids.result", "inspection_ids.attempt",
                 "inspection_ids.follow_up")
    def _compute_inspection_follow_up(self):
        for rec in self:
            failed = rec.inspection_ids.filtered(lambda i: i.result == "failed").sorted(
                lambda i: (i.attempt, i.id))
            rec.last_failed_inspection_id = failed[-1:] if rec.inspection_failed else False
            rec.inspection_attempts = max(rec.inspection_ids.mapped("attempt") or [0])
            rec.inspection_follow_up = rec.last_failed_inspection_id.follow_up or "none"

    def action_ui_send_to_repair(self):
        self.ensure_one()
        return self.last_failed_inspection_id.action_send_to_repair()

    def action_ui_reinspect(self):
        self.ensure_one()
        return self.last_failed_inspection_id.action_reinspect()
