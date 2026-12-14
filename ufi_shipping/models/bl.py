"""Bill of lading as its own record: one B/L can cover several containers (container bookings).

Each container keeps its own booking (cars, WIP, cost). The B/L joins them: it is issued, held for payment
and released for all its containers at once. The booking's B/L number and flags are kept in step, so the
rest of the app (dashboard, car stages, guide) keeps working.
"""
from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from .booking import PAID_STATES


class UfiBl(models.Model):
    _name = "ufi.bl"
    _description = "Bill of lading"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "id desc"

    name = fields.Char("B/L number", required=True, tracking=True, copy=False,
                       help="The number on the shipping line's B/L.")
    state = fields.Selection([("draft", "Draft"), ("issued", "Issued, held"), ("released", "Released"),
                              ("cancel", "Cancelled")], default="draft", required=True, tracking=True, index=True)
    container_ids = fields.Many2many(
        "ufi.booking.container", "ufi_bl_container_rel", "bl_id", "container_id", "Containers",
        domain="[('booking_id.state', 'not in', ('draft', 'cancel'))]",
        help="Any containers, also from different bookings, with the same shipping line and destination.")
    roro_booking_ids = fields.Many2many(
        "ufi.booking", "ufi_bl_roro_rel", "bl_id", "booking_id", "RoRo bookings",
        domain="[('booking_type', '=', 'roro'), ('state', 'not in', ('draft', 'cancel'))]",
        help="RoRo has no container: add the RoRo booking itself.")
    booking_ids = fields.Many2many("ufi.booking", "ufi_bl_booking_rel", "bl_id", "booking_id", "Bookings",
                                   compute="_compute_booking_ids", store=True)
    carrier_id = fields.Many2one("res.partner", "Shipping line", compute="_compute_from_bookings", store=True,
                                 readonly=False, domain=[("ufi_is_carrier", "=", True)])
    vessel_id = fields.Many2one("ufi.vessel", "Vessel", compute="_compute_from_bookings", store=True, readonly=False)
    voyage = fields.Char(compute="_compute_from_bookings", store=True, readonly=False)
    pol_id = fields.Many2one("ufi.port", "Port of loading", compute="_compute_from_bookings", store=True,
                             readonly=False)
    pod_id = fields.Many2one("ufi.port", "Destination port", compute="_compute_from_bookings", store=True,
                             readonly=False)
    shipper = fields.Char(default=lambda self: self.env.company.name)
    consignee_id = fields.Many2one("res.partner", "Consignee (customer)", tracking=True,
                                   help="Leave empty when the B/L covers every customer in its containers.")
    notify_party = fields.Char("Notify party")
    issue_date = fields.Date(readonly=True, copy=False)
    release_date = fields.Date(readonly=True, copy=False)
    released_early_by = fields.Many2one("res.users", "Early release approved by", readonly=True, copy=False)

    container_count = fields.Integer("Container count", compute="_compute_counts")
    car_count = fields.Integer("Car count", compute="_compute_counts")
    container_list = fields.Char("Container numbers", compute="_compute_counts")
    vehicle_ids = fields.Many2many("ufi.vehicle", string="Cars", compute="_compute_counts")
    invoice_ids = fields.Many2many("account.move", string="Customer invoices", compute="_compute_payment")
    amount_due = fields.Monetary("Still to pay", compute="_compute_payment", currency_field="currency_id")
    to_invoice_amount = fields.Monetary("Waiting to be invoiced", compute="_compute_payment",
                                        currency_field="currency_id")
    paid = fields.Boolean("Fully paid", compute="_compute_payment")
    next_step = fields.Char(compute="_compute_payment")
    company_id = fields.Many2one("res.company", default=lambda self: self.env.company, required=True)
    currency_id = fields.Many2one(related="company_id.currency_id")

    _name_uniq = models.Constraint("UNIQUE(name, company_id)", "This B/L number already exists.")

    # ------------------------------------------------------------------
    @api.depends("container_ids", "container_ids.booking_id", "roro_booking_ids")
    def _compute_booking_ids(self):
        for rec in self:
            rec.booking_ids = rec.container_ids.booking_id | rec.roro_booking_ids

    @api.depends("booking_ids")
    def _compute_from_bookings(self):
        for rec in self:
            first = rec.booking_ids[:1]
            if first:
                rec.carrier_id = rec.carrier_id or first.carrier_id
                rec.vessel_id = rec.vessel_id or first.vessel_id
                rec.voyage = rec.voyage or first.voyage
                rec.pol_id = rec.pol_id or first.pol_id
                rec.pod_id = rec.pod_id or first.pod_id

    @api.depends("container_ids", "container_ids.vehicle_ids.loaded", "container_ids.container_number",
                 "roro_booking_ids.vehicle_ids.loaded",
                 "consignee_id")
    def _compute_counts(self):
        for rec in self:
            cars = rec._cars()
            rec.vehicle_ids = cars
            rec.car_count = len(cars)
            rec.container_count = len(rec.container_ids)
            rec.container_list = ", ".join(rec.container_ids.mapped("name") + [
                f"{b.name} (RoRo)" for b in rec.roro_booking_ids])

    def _cars(self):
        self.ensure_one()
        cars = (self.container_ids.vehicle_ids | self.roro_booking_ids.vehicle_ids).filtered("loaded")
        if self.consignee_id:
            cars = cars.filtered(lambda v: v.partner_id == self.consignee_id)
        return cars

    def _customers(self):
        self.ensure_one()
        return self.consignee_id or self.booking_ids.customer_line_ids.partner_id

    def _invoices(self):
        """Posted customer invoices for these containers (and their cars), for the B/L's customers."""
        self.ensure_one()
        moves = self.env["account.move"]
        for booking in self.booking_ids:
            moves |= booking.sudo()._ui_moves()
        customers = self._customers()
        return moves.filtered(lambda m: m.move_type == "out_invoice" and m.state != "cancel"
                              and (not customers or m.partner_id.commercial_partner_id in customers.commercial_partner_id))

    def _waiting(self):
        self.ensure_one()
        charges = self.env["ufi.charge"].sudo()
        for booking in self.booking_ids:
            charges |= booking.sudo()._ui_waiting_charges()
        customers = self._customers()
        return charges.filtered(lambda c: not customers or c.partner_id in customers)

    @api.depends("booking_ids", "consignee_id", "state")
    def _compute_payment(self):
        for rec in self:
            invoices = rec._invoices() if rec.id or rec.booking_ids else self.env["account.move"]
            waiting = rec._waiting()
            posted = invoices.filtered(lambda m: m.state == "posted")
            rec.invoice_ids = invoices
            rec.amount_due = sum(posted.mapped("amount_residual"))
            rec.to_invoice_amount = sum(waiting.mapped("amount"))
            rec.paid = bool(posted) and not waiting and not invoices.filtered(lambda m: m.state == "draft") \
                and all(m.payment_state in PAID_STATES for m in posted)
            if rec.state == "draft":
                step = ("Add the containers this B/L covers, check the number, then press Issue B/L."
                        if not rec.booking_ids else "Press Issue B/L when the shipping line has issued it.")
            elif rec.state == "issued" and rec.to_invoice_amount:
                step = "Invoice the customers first (Invoice booking on each container), then wait for payment."
            elif rec.state == "issued" and not rec.paid:
                step = "Held until the customer pays. Press Release B/L when paid (or release early with approval)."
            elif rec.state == "issued":
                step = "Everything is paid. Press Release B/L."
            else:
                step = False
            rec.next_step = step

    # ------------------------------------------------------------------
    @api.constrains("container_ids", "roro_booking_ids", "consignee_id")
    def _check_bookings(self):
        for rec in self:
            if len(rec.booking_ids.carrier_id) > 1:
                raise ValidationError("All containers on one B/L must be with the same shipping line.")
            if len(rec.booking_ids.pod_id) > 1:
                raise ValidationError("All containers on one B/L must go to the same destination port.")
            if rec.consignee_id:
                missing = rec.booking_ids.filtered(lambda b: rec.consignee_id not in b.customer_line_ids.partner_id)
                if missing:
                    raise ValidationError(f"{rec.consignee_id.name} has no cars in: "
                                          + ", ".join(missing.mapped("name")))

    # ------------------------------------------------------------------
    def _sync_bookings(self):
        """Keep the booking's B/L number and flags (used by car stages and the dashboard) in step."""
        for booking in self.booking_ids:
            bls = booking.bl_ids.filtered(lambda b: b.state in ("issued", "released"))
            # every container in use (with loaded cars) must be on an issued B/L
            used = booking._ufi_used_containers()
            covered = used.filtered(lambda c: c.bl_ids.filtered(lambda b: b.state in ("issued", "released")))
            issued = bool(bls) and covered == used
            vals = {"bl_number": ", ".join(bls.mapped("name")) or False,
                    "bl_issued": issued,
                    "bl_released": issued and all(b.state == "released" for b in bls)}
            booking.write(vals)
            booking._sync_vehicle_states()
        for rec in self:
            if rec.state in ("issued", "released"):
                rec._cars().write({"bl_number": rec.name})

    def action_issue(self):
        for rec in self:
            if not rec.booking_ids:
                raise UserError("Add at least one container (or RoRo booking) to the B/L first.")
            not_loaded = rec.booking_ids.filtered(lambda b: b.state not in ("closed", "shipped", "done"))
            if not_loaded:
                raise UserError("Close these containers before issuing the B/L: " + ", ".join(not_loaded.mapped("name")))
            no_papers = rec.booking_ids.filtered(lambda b: not b.export_papers_done)
            if no_papers:
                raise UserError("Export papers are not done for: " + ", ".join(no_papers.mapped("name"))
                                + ". Press Export papers done on each container first.")
            rec.write({"state": "issued", "issue_date": fields.Date.context_today(rec)})
            rec._sync_bookings()
            rec.booking_ids._notify_customers(f"B/L {rec.name} is ready ({rec.container_count} container(s)).")

    def action_release(self):
        is_manager = self.env.user.has_group("ufi_shipping.group_ufi_admin") \
            or self.env.user.has_group("ufi_shipping.group_ufi_operator")
        for rec in self:
            if rec.state != "issued":
                raise UserError("Issue the B/L first.")
            if not rec.paid:
                if not is_manager:
                    raise UserError("The customer has not paid every invoice for this B/L. "
                                    "The operator or a UFI administrator must approve an early release.")
                rec.released_early_by = self.env.user
                rec.booking_ids.write({"bl_release_approved_by": self.env.user.id})
                rec.message_post(body=f"B/L released before full payment, approved by {self.env.user.name}.")
            rec.write({"state": "released", "release_date": fields.Date.context_today(rec)})
            rec._sync_bookings()

    def action_draft(self):
        self.write({"state": "draft", "issue_date": False})
        self._sync_bookings()

    def action_cancel(self):
        if self.filtered(lambda b: b.state == "released"):
            raise UserError("A released B/L cannot be cancelled.")
        self.write({"state": "cancel"})
        self._sync_bookings()

    def action_open_cars(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "name": f"Cars on B/L {self.name}", "res_model": "ufi.vehicle",
                "view_mode": "list,form", "domain": [("id", "in", self._cars().ids)]}

    def action_open_invoices(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "name": f"Invoices for B/L {self.name}", "res_model": "account.move",
                "view_mode": "list,form", "domain": [("id", "in", self._invoices().ids)]}


class UfiBookingBl(models.Model):
    _inherit = "ufi.booking"

    bl_ids = fields.Many2many("ufi.bl", "ufi_bl_booking_rel", "booking_id", "bl_id", "Bills of lading", copy=False)
    bl_count = fields.Integer(compute="_compute_bl_count")

    def _compute_bl_count(self):
        for rec in self:
            rec.bl_count = len(rec.bl_ids.filtered(lambda b: b.state != "cancel"))

    def _ufi_used_containers(self):
        """Containers with loaded cars (or every container when none is loaded yet)."""
        self.ensure_one()
        if self.booking_type != "container":
            return self.env["ufi.booking.container"]
        if not self.container_ids:
            self._ufi_first_container({"container_number": self.container_number, "seal_number": self.seal_number})
        return self.container_ids.filtered("loaded_count") or self.container_ids

    def action_guide_bl(self):
        """Open the B/L for this container, or start one with this container on it."""
        self.ensure_one()
        bl = self.bl_ids.filtered(lambda b: b.state != "cancel")[:1]
        if bl:
            return {"type": "ir.actions.act_window", "res_model": "ufi.bl", "res_id": bl.id, "view_mode": "form",
                    "views": [[False, "form"]]}
        return {"type": "ir.actions.act_window", "res_model": "ufi.bl", "view_mode": "form",
                "views": [[False, "form"]], "name": "New B/L",
                "context": {"default_container_ids": [(6, 0, self._ufi_used_containers().ids)]}
                if self.booking_type == "container" else {"default_roro_booking_ids": [(6, 0, self.ids)]}}

    def action_issue_bl(self):
        """With a B/L record, issue goes through it (all its containers); otherwise the old way (number only)."""
        for rec in self:
            bls = rec.bl_ids.filtered(lambda b: b.state == "draft")
            if bls:
                bls.action_issue()
            elif not rec.bl_ids.filtered(lambda b: b.state in ("issued", "released")):
                if not rec.bl_number:
                    raise UserError("Press Make B/L to enter the B/L number and the containers it covers.")
                bl = self.env["ufi.bl"].search([("name", "=", rec.bl_number), ("company_id", "=", rec.company_id.id)],
                                               limit=1) or self.env["ufi.bl"].create(
                    {"name": rec.bl_number, "container_ids": [(6, 0, rec._ufi_used_containers().ids)],
                     "roro_booking_ids": [(6, 0, rec.filtered(lambda b: b.booking_type == "roro").ids)],
                     "company_id": rec.company_id.id})
                if rec not in bl.booking_ids:
                    if rec.booking_type == "roro":
                        bl.roro_booking_ids = [(4, rec.id)]
                    else:
                        bl.container_ids = [(4, c.id) for c in rec._ufi_used_containers()]
                if bl.state == "draft":
                    bl.action_issue()
        return True

    def action_release_bl(self):
        """Releasing from a container releases its B/L(s), and so every container on them."""
        for rec in self:
            bls = rec.bl_ids.filtered(lambda b: b.state == "issued")
            if not bls:
                raise UserError("Issue the B/L first (Make B/L, then Issue B/L).")
            bls.action_release()
        return True
