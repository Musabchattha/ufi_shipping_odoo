"""Master B/L: the one the shipping line gives to UFI (UFI is its shipper). One can cover several containers.

Customers never get this one. Under it UFI gives every customer a B/L of its own, for that customer's cars
only (house B/L, see house_bl.py). Those are held for payment and released customer by customer; the master
counts as released when all of them are. The booking's B/L number (master) and flags are kept in step, so
the rest of the app (dashboard, car stages, guide) keeps working.
"""
from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from .booking import PAID_STATES


class UfiBl(models.Model):
    _name = "ufi.bl"
    _description = "Master B/L"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "id desc"

    name = fields.Char("Master B/L number", required=True, tracking=True, copy=False,
                       help="The number on the shipping line's B/L.")
    state = fields.Selection([("draft", "Draft"), ("issued", "Received"), ("released", "All customer B/Ls released"),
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
    consignee_id = fields.Many2one("res.partner", "Consignee (our agent at destination)", tracking=True,
                                   help="On the shipping line's B/L: usually UFI's agent at the destination port. "
                                        "Customers are named on their own B/Ls, not here.")
    house_ids = fields.One2many("ufi.house.bl", "master_id", "Customer B/Ls")
    house_summary = fields.Char("Customer B/Ls released", compute="_compute_house_summary")
    missing_car_count = fields.Integer("Cars without a customer B/L", compute="_compute_house_summary")
    notify_party = fields.Char("Notify party")
    issue_date = fields.Date(readonly=True, copy=False)
    release_date = fields.Date(readonly=True, copy=False)
    released_early_by = fields.Many2one("res.users", "Early release approved by", readonly=True, copy=False)

    container_count = fields.Integer("Container count", compute="_compute_counts")
    car_count = fields.Integer("Car count", compute="_compute_counts")
    container_list = fields.Char("Container numbers", compute="_compute_counts")
    vehicle_ids = fields.Many2many("ufi.vehicle", string="Cars", compute="_compute_counts")
    invoice_ids = fields.Many2many("account.move", string="Customer invoices", compute="_compute_payment", compute_sudo=True)
    amount_due = fields.Monetary("Still to pay", compute="_compute_payment", compute_sudo=True, currency_field="currency_id")
    to_invoice_amount = fields.Monetary("Waiting to be invoiced", compute="_compute_payment", compute_sudo=True,
                                        currency_field="currency_id")
    paid = fields.Boolean("Fully paid", compute="_compute_payment", compute_sudo=True)
    next_step = fields.Char(compute="_compute_payment", compute_sudo=True)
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
                 "roro_booking_ids.vehicle_ids.loaded")
    def _compute_counts(self):
        for rec in self:
            cars = rec._cars()
            rec.vehicle_ids = cars
            rec.car_count = len(cars)
            rec.container_count = len(rec.container_ids)
            rec.container_list = ", ".join(rec.container_ids.mapped("name") + [
                f"{b.display_name} (RoRo)" for b in rec.roro_booking_ids])

    def _cars(self):
        self.ensure_one()
        return (self.container_ids.vehicle_ids | self.roro_booking_ids.vehicle_ids).filtered("loaded")

    @api.depends("house_ids.state", "container_ids.vehicle_ids.house_bl_id", "roro_booking_ids.vehicle_ids.house_bl_id")
    def _compute_house_summary(self):
        for rec in self:
            houses = rec.house_ids.filtered(lambda h: h.state != "cancel")
            done = houses.filtered(lambda h: h.state == "released")
            rec.house_summary = f"{len(done)} of {len(houses)}" if houses else False
            rec.missing_car_count = len(rec._cars().filtered(lambda c: not c.house_bl_id))

    def _customers(self):
        self.ensure_one()
        return self._cars().partner_id or self.booking_ids.customer_line_ids.partner_id

    def _invoices(self):
        """Posted customer invoices for these containers (and their cars), for the B/L's customers."""
        self.ensure_one()
        return self.booking_ids._ufi_customer_invoices(self._customers())

    def _waiting(self):
        self.ensure_one()
        return self.booking_ids._ufi_customer_waiting(self._customers())

    @api.depends("booking_ids", "state", "house_ids.state",
                 "container_ids.vehicle_ids.house_bl_id", "roro_booking_ids.vehicle_ids.house_bl_id")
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
                step = ("Add the containers this master B/L covers and check the number."
                        if not rec.booking_ids else
                        "When the shipping line has given you this B/L, press Master B/L received. "
                        "Every customer then gets a B/L for their own cars.")
            elif rec.state == "issued" and rec.missing_car_count:
                step = f"{rec.missing_car_count} car(s) are on no customer B/L yet. Press Make customer B/Ls."
            elif rec.state == "issued" and rec.to_invoice_amount:
                step = "Invoice the customers first (Invoice booking on each container), then wait for payment."
            elif rec.state == "issued" and not rec.paid:
                step = "Each customer B/L is held until that customer pays. Press Release paid B/Ls when payments come in."
            elif rec.state == "issued":
                step = "Everything is paid. Press Release paid B/Ls."
            else:
                step = False
            rec.next_step = step

    # ------------------------------------------------------------------
    @api.constrains("container_ids", "roro_booking_ids")
    def _check_bookings(self):
        for rec in self:
            if len(rec.booking_ids.carrier_id) > 1:
                raise ValidationError("All containers on one B/L must be with the same shipping line.")
            if len(rec.booking_ids.pod_id) > 1:
                raise ValidationError("All containers on one B/L must go to the same destination port.")

    # ------------------------------------------------------------------
    def _sync_bookings(self):
        """Keep the booking's B/L number and flags (used by car stages and the dashboard) in step."""
        # whoever may issue or release a B/L also moves its bookings and cars (accounts only read those)
        self = self.sudo()
        for rec in self.filtered(lambda b: b.state == "issued"):
            cars = rec._cars()
            if cars and all(c.house_bl_id.state == "released" for c in cars):
                rec.write({"state": "released", "release_date": fields.Date.context_today(rec)})
        for booking in self.booking_ids:
            bls = booking.bl_ids.filtered(lambda b: b.state in ("issued", "released"))
            # every container in use (with loaded cars) must be on an issued B/L
            used = booking._ufi_used_containers()
            covered = used.filtered(lambda c: c.bl_ids.filtered(lambda b: b.state in ("issued", "released")))
            issued = bool(bls) and covered == used
            vals = {"bl_number": ", ".join(bls.mapped("name")) or False,
                    "bl_issued": issued,
                    "bl_released": issued and all(b.state == "released" for b in bls)
                    and all(c.house_bl_id.state == "released" for c in booking.vehicle_ids.filtered("loaded"))}
            booking.write(vals)
            booking._sync_vehicle_states()

    def action_make_house(self):
        """One B/L per customer (and consignee) for the cars that have none yet. Cars taken off the master leave their B/L."""
        House = self.env["ufi.house.bl"]
        made = House
        for rec in self:
            if rec.state == "cancel":
                raise UserError("This master B/L is cancelled.")
            cars = rec._cars()
            gone = rec.house_ids.filtered(lambda h: h.state == "draft").vehicle_ids - cars
            gone.sudo().write({"house_bl_id": False})
            waiting = cars.filtered(lambda c: not c.house_bl_id)
            # cars of one customer that go to different consignees get separate B/Ls
            for (partner, consignee), own in waiting.grouped(
                    lambda c: (c.partner_id, c.consignee_id or c.partner_id)).items():
                house = rec.house_ids.filtered(lambda h: h.state == "draft" and h.partner_id == partner
                                               and h.consignee_id == consignee)[:1] \
                    or House.create({"master_id": rec.id, "partner_id": partner.id, "consignee_id": consignee.id})
                own.sudo().write({"house_bl_id": house.id})
                made |= house
            rec.house_ids.filtered(lambda h: h.state == "draft" and not h.vehicle_ids).action_cancel()
            if rec.state == "issued":
                (made & rec.house_ids).action_issue()
        return True

    def action_issue(self):
        for rec in self:
            if not rec.booking_ids:
                raise UserError("Add at least one container (or RoRo booking) to the master B/L first.")
            not_loaded = rec.booking_ids.filtered(lambda b: b.state not in ("closed", "shipped", "done"))
            if not_loaded:
                raise UserError("Close these containers before issuing the B/L: " + ", ".join(not_loaded.mapped("name")))
            no_papers = rec.booking_ids.filtered(lambda b: not b.export_papers_done)
            if no_papers:
                raise UserError("Export papers are not done for: " + ", ".join(no_papers.mapped("name"))
                                + ". Press Export papers done on each container first.")
            rec.write({"state": "issued", "issue_date": fields.Date.context_today(rec)})
            rec.action_make_house()
            rec.house_ids.filtered(lambda h: h.state == "draft").action_issue()
            rec._sync_bookings()

    def action_release(self):
        """Release the B/L of every customer who has paid. The others stay held: releasing one of those
        before payment is done on that customer's own B/L, and is recorded."""
        for rec in self:
            if rec.state != "issued":
                raise UserError("Press Master B/L received first.")
            if not rec._cars():  # nothing to give to a customer
                rec.write({"state": "released", "release_date": fields.Date.context_today(rec)})
                rec._sync_bookings()
        held = self.house_ids.filtered(lambda h: h.state == "issued")
        paid = held.filtered("paid")
        if held and not paid:
            raise UserError("No customer has paid everything yet: " + ", ".join(
                f"{h.partner_id.name} ({h.name})" for h in held)
                + ". To release one before payment, press Release early on that customer's B/L.")
        paid.action_release()
        return True

    def action_draft(self):
        if self.house_ids.filtered(lambda h: h.state == "released"):
            raise UserError("A customer B/L under this master is already released.")
        self.write({"state": "draft", "issue_date": False})
        self.house_ids.filtered(lambda h: h.state == "issued").write({"state": "draft", "issue_date": False})
        self._sync_bookings()

    def action_cancel(self):
        if self.filtered(lambda b: b.state == "released") or self.house_ids.filtered(lambda h: h.state == "released"):
            raise UserError("A B/L that is already released to a customer cannot be cancelled.")
        self.house_ids.filtered(lambda h: h.state != "cancel").action_cancel()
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
    house_bl_ids = fields.Many2many("ufi.house.bl", string="Customer B/Ls", compute="_compute_house_bl_ids")

    @api.depends("vehicle_ids.house_bl_id")
    def _compute_house_bl_ids(self):
        for rec in self:
            rec.house_bl_ids = rec.vehicle_ids.house_bl_id

    def _ufi_customer_invoices(self, customers):
        """Customer invoices (not cancelled) for these bookings and their cars, for these customers."""
        moves = self.env["account.move"].sudo()
        for booking in self:
            moves |= booking.sudo()._ui_moves()
        owners = customers.commercial_partner_id
        return moves.filtered(lambda m: m.move_type == "out_invoice" and m.state != "cancel"
                              and (not owners or m.partner_id.commercial_partner_id in owners))

    def _ufi_customer_waiting(self, customers):
        """Lines of these customers on these bookings and cars that are not on an invoice yet."""
        charges = self.env["ufi.charge"].sudo()
        for booking in self:
            charges |= booking.sudo()._ui_waiting_charges()
        return charges.filtered(lambda c: not customers or c.partner_id in customers)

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
                    raise UserError("Type the master B/L number from the shipping line first.")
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
        """Release the B/L of every customer on this booking who has paid."""
        for rec in self:
            bls = rec.bl_ids.filtered(lambda b: b.state == "issued")
            if not bls:
                raise UserError("Record the master B/L first (Master B/L received).")
            held = rec.house_bl_ids.filtered(lambda h: h.state == "issued")
            if not held and not rec.vehicle_ids.filtered("loaded"):
                bls.action_release()
                continue
            paid = held.filtered("paid")
            if not paid:
                raise UserError("No customer has paid everything yet. To release one customer's B/L before payment, "
                                "press Release early on their line.")
            paid.action_release()
        return True
