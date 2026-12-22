"""What a customer sees on the customer portal (/my).

Customers have no rights at all on the UFI records. The portal pages get plain values prepared here, so prices
UFI pays, profit, notes and other customers never leave the server, whatever the customer tries.
"""
import ipaddress
from urllib.parse import quote, urlsplit

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools.misc import format_date

STAGES = [("order", "Order received"), ("yard", "At our yard"), ("loaded", "Loaded"), ("sailed", "On the way"),
          ("arrived", "Arrived")]
STAGE_ORDER = [key for key, _label in STAGES]
STAGE_COLOR = {"order": "light border", "yard": "info", "loaded": "primary", "sailed": "warning", "arrived": "success"}


class UfiVehiclePortal(models.Model):
    _inherit = "ufi.vehicle"

    def _portal_booking(self):
        """The booking as far as the customer may know it: not while it is a draft."""
        return self.booking_id.filtered(lambda b: b.state not in ("draft", "cancel"))

    def _portal_stage(self):
        self.ensure_one()
        if self.state == "closed":
            return "arrived"
        if self.state == "transit" or (self.loaded and self.booking_id.state in ("shipped", "done")):
            return "sailed"
        if self.loaded:
            return "loaded"
        return "order" if self.state in ("new", "pickup") else "yard"

    def _portal_data(self):
        """Everything a customer may read about these cars, as plain values."""
        result = []
        today = fields.Date.context_today(self)
        for car in self:
            booking, stage = car._portal_booking(), car._portal_stage()
            arrived_at = min(car.yard_stay_ids.filtered("checkin_date").mapped("checkin_date"), default=False)
            day = lambda d: format_date(self.env, d, date_format="d MMM yyyy") if d else ""
            notes = {
                "order": "Being brought to our yard" if car.state == "pickup" else "",
                "yard": f"Came in on {day(fields.Datetime.context_timestamp(car, arrived_at).date())}" if arrived_at else "",
                "loaded": f"Container {car.container_number}" if car.loaded and car.container_number else "",
                "sailed": (f"Planned sailing {day(booking.etd)}" if stage in ("order", "yard", "loaded")
                           else f"Sailing date {day(booking.etd)}") if booking.etd else "",
                "arrived": f"Expected {day(booking.eta)}" if booking.eta and stage != "arrived" else "",
            }
            now = STAGE_ORDER.index(stage)
            result.append({
                "id": car.id,
                "chassis": car.chassis_number,
                "title": " ".join(str(x) for x in (car.make_id.name, car.model_id.name, car.year) if x) or "Car",
                "color": car.color or "",
                "lot": car.lot_number or "",
                "auction": car.auction_house_id.name or "",
                "stage": stage,
                "stage_label": "Being picked up" if car.state == "pickup" and stage == "order" else dict(STAGES)[stage],
                "stage_color": STAGE_COLOR[stage],
                "steps": [{"label": label, "note": notes[key], "done": i < now or stage == "arrived",
                           "now": i == now and stage != "arrived"} for i, (key, label) in enumerate(STAGES)],
                "yard": car.yard_id.name or "" if stage == "yard" else "",
                "destination": (booking.pod_id or car.destination_port_id).name or "",
                "inspection": {"passed": "Passed", "failed": "Did not pass"}.get(
                    car.inspection_result, "Not done yet" if car.inspection_needed and stage in ("order", "yard") else ""),
                "repair": car.repair_open,
                "container": (car.container_number or "") if car.loaded else "",
                "eta": day(booking.eta),
                "late": bool(booking.eta and stage == "sailed" and booking.eta < today),
                "shipment": booking.name or "",
                "shipment_id": booking.id,
                "shipment_label": " ".join(x for x in (booking.vessel_id.name, booking.voyage) if x),
                "bl": car.house_bl_id.filtered(lambda h: h.state in ("issued", "released"))._portal_data()[:1],
            })
        return result


class UfiBookingPortal(models.Model):
    _inherit = "ufi.booking"

    def _portal_data(self, cars):
        """These shipments, with only the given cars (the customer's own)."""
        result = []
        day = lambda d: format_date(self.env, d, date_format="d MMM yyyy") if d else ""
        for rec in self:
            mine = cars.filtered(lambda c: c.booking_id == rec)
            stages = [STAGE_ORDER.index(car._portal_stage()) for car in mine]
            if rec.state in ("open", "vanning"):
                label, color = "Being loaded" if any(mine.mapped("loaded")) else "Booked", "light border"
            elif rec.state == "closed":
                label, color = "Loaded", STAGE_COLOR["loaded"]
            elif stages and min(stages) == STAGE_ORDER.index("arrived"):
                label, color = "Arrived", STAGE_COLOR["arrived"]
            else:
                label, color = "On the way", STAGE_COLOR["sailed"]
            boxes = mine.filtered("loaded").container_id
            result.append({
                "id": rec.id, "name": rec.name, "label": label, "color": color,
                "roro": rec.booking_type == "roro",
                "line": rec.carrier_id.name or "",
                "vessel": " ".join(x for x in (rec.vessel_id.name, rec.voyage) if x),
                "from": rec.pol_id.name or "", "to": rec.pod_id.name or "",
                "etd": day(rec.etd), "eta": day(rec.eta),
                "car_count": len(mine),
                "containers": [{"number": box.container_number or "", "seal": box.seal_number or "",
                                "cars": len(mine.filtered(lambda c: c.container_id == box))}
                               for box in boxes if box.container_number],
            })
        return result


class UfiHouseBlPortal(models.Model):
    _inherit = "ufi.house.bl"

    def _portal_data(self):
        result = []
        day = lambda d: format_date(self.env, d, date_format="d MMM yyyy") if d else ""
        for rec in self:
            if rec.state == "released":
                label, color = "Released", "success"
                text = {"original": "We send you the signed originals. The copy here is for your own files.",
                        "telex": "No paper is needed to collect the cars at the destination.",
                        "seaway": "The consignee collects the cars without a paper."}[rec.bl_type]
            elif rec.paid:
                label, color, text = "Being released", "info", "Your payment has arrived. We release it soon."
            else:
                label, color, text = "Waiting for payment", "warning", "We release it when your invoices are paid."
            result.append({
                "id": rec.id, "name": rec.name, "label": label, "color": color, "text": text,
                "type": dict(rec._fields["bl_type"].selection)[rec.bl_type],
                "issue_date": day(rec.issue_date), "release_date": day(rec.release_date),
                "consignee": rec.consignee_id.name or "", "to": rec.pod_id.name or "",
                "containers": rec.container_list or "",
                "cars": [{"id": car.id, "chassis": car.chassis_number, "model": car.model_id.name or ""}
                         for car in rec.vehicle_ids],
            })
        return result

    def _print_copies(self):
        # A customer must not be able to print signed-looking originals: those are printed by UFI only.
        if self.env.context.get("ufi_portal_copy") and self.state == "released" and self.bl_type == "original":
            return ["COPY - NON-NEGOTIABLE"]
        return super()._print_copies()


class ResPartnerPortal(models.Model):
    _inherit = "res.partner"

    ufi_portal_state = fields.Selection(
        [("none", "No portal"), ("invited", "Invited"), ("active", "Uses portal")], string="Customer portal",
        compute="_compute_ufi_portal_state", compute_sudo=True)

    @api.depends("user_ids.active", "user_ids.share")
    def _compute_ufi_portal_state(self):
        for rec in self:
            users = rec.user_ids.filtered(lambda u: u.active and u._is_portal())
            rec.ufi_portal_state = "none" if not users else "active" if any(users.mapped("login_date")) else "invited"

    # what belongs to this customer (the company and all its contact persons) ------------------------------
    def _ufi_portal_domain(self):
        self.ensure_one()
        return [("partner_id", "child_of", self.sudo().commercial_partner_id.id)]

    def _ufi_portal_cars(self):
        return self.env["ufi.vehicle"].sudo().search(self._ufi_portal_domain())

    def _ufi_portal_bls(self):
        return self.env["ufi.house.bl"].sudo().search(
            self._ufi_portal_domain() + [("state", "in", ("issued", "released"))])

    def _ufi_portal_invoices(self):
        return self.env["account.move"].sudo().search(self._ufi_portal_domain() + [
            ("state", "=", "posted"), ("move_type", "in", ("out_invoice", "out_refund"))])

    def _ufi_portal_to_pay(self):
        """[(amount, currency)], credit notes taken off."""
        totals = {}
        for move in self._ufi_portal_invoices():
            sign = -1 if move.move_type == "out_refund" else 1
            totals[move.currency_id] = totals.get(move.currency_id, 0) + sign * move.amount_residual
        return [(amount, currency) for currency, amount in totals.items() if currency.compare_amounts(amount, 0) > 0]

    def action_ufi_portal_access(self):
        """Small window to give this customer a login."""
        self.ensure_one()
        wizard = self.env["ufi.portal.invite"].create({"partner_id": self.id, "email": self.email})
        return wizard._reopen()


class UfiPortalInvite(models.TransientModel):
    """Give one customer a login and a link to choose their password, to send by WhatsApp or email."""
    _name = "ufi.portal.invite"
    _description = "Customer portal access"

    partner_id = fields.Many2one("res.partner", "Customer", required=True, readonly=True, ondelete="cascade")
    email = fields.Char("Email (their login name)")
    portal_state = fields.Selection(related="partner_id.ufi_portal_state", string="Access")
    login = fields.Char("Login name", compute="_compute_login", compute_sudo=True)
    link = fields.Char("Link for the customer", readonly=True)
    emailed = fields.Boolean(readonly=True)
    office_only = fields.Boolean(compute="_compute_office_only")

    @api.depends("partner_id")
    def _compute_login(self):
        for rec in self:
            rec.login = rec.partner_id.user_ids.filtered("active")[:1].login

    @api.depends("link")
    def _compute_office_only(self):
        """The app's address cannot be reached from the internet, so a customer cannot open the link."""
        for rec in self:
            host = urlsplit(rec.partner_id.get_base_url()).hostname or ""
            try:
                rec.office_only = not ipaddress.ip_address(host).is_global
            except ValueError:
                rec.office_only = "." not in host or host.endswith((".local", ".lan", ".internal"))

    def _check_may_invite(self):
        self.ensure_one()
        user = self.env.user
        if not (user.has_group("ufi_shipping.group_ufi_sales") or user.has_group("ufi_shipping.group_ufi_admin")):
            raise AccessError("Only Sales or an administrator can change a customer's portal access.")
        # never make a password link for somebody who works in the app
        if self.partner_id.sudo().with_context(active_test=False).user_ids.filtered(lambda u: u._is_internal()):
            raise UserError(f"{self.partner_id.name} is a staff member, not a customer. Change staff logins in Settings > Users.")

    def _reopen(self):
        return {"type": "ir.actions.act_window", "name": f"Customer portal: {self.partner_id.name}",
                "res_model": "ufi.portal.invite", "res_id": self.id, "view_mode": "form", "target": "new"}

    def _line(self):
        """Odoo's own portal line for this customer: it creates and checks the login."""
        wizard = self.env["portal.wizard"].sudo().create({"partner_ids": [(6, 0, self.partner_id.ids)]})
        line = wizard.user_ids
        if self.email:
            line.email = self.email
        return line

    def action_give_access(self):
        self._check_may_invite()
        if not (self.email or "").strip():
            raise UserError("Type the customer's email address first. It is their login name.")
        line = self._line()
        if not line.is_portal:
            line._assert_user_email_uniqueness()
            line._update_partner_email()
            user = line.user_id.sudo() or line._create_user()
            user.write({"active": True, "group_ids": [(4, self.env.ref("base.group_portal").id),
                                                       (3, self.env.ref("base.group_public").id)]})
        return self.action_new_link()

    def action_new_link(self):
        """A fresh link to choose a password. It works for 6 days and stops working once it is used."""
        self._check_may_invite()
        line = self._line()
        if not line.is_portal:
            raise UserError("Press Give access first.")
        partner = self.partner_id.sudo()
        partner.signup_prepare()
        self.link = partner._get_signup_url_for_action()[partner.id]
        self.emailed = False
        if self.env["ir.mail_server"].sudo().search_count([], limit=1):
            line._send_email()
            self.emailed = True
        return self._reopen()

    def action_whatsapp(self):
        self._check_may_invite()
        text = (f"Hello {self.partner_id.name}, you can now follow your cars, shipments, B/Ls and invoices online. "
                f"Open this link and choose a password: {self.link}\nYour login name is {self.login}.")
        return {"type": "ir.actions.act_url", "url": "https://wa.me/?text=" + quote(text), "target": "new"}

    def action_stop_access(self):
        self._check_may_invite()
        users = self.partner_id.sudo().user_ids.filtered(lambda u: u._is_portal())
        self.partner_id.sudo().signup_type = False
        users.write({"active": False})
        self.link = False
        return self._reopen()


class AccountMovePortal(models.Model):
    _inherit = "account.move"

    @api.model
    def _ufi_portal_by_invitation(self):
        """Safe start for the portal: logins by invitation only, and no Pay button while UFI has no online payments."""
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("auth_signup.invitation_scope", "b2b")
        if "payment.provider" in self.env and not self.env["payment.provider"].sudo().search_count(
                [("state", "!=", "disabled")], limit=1):
            params.set_param("account_payment.enable_portal_payment", "False")

    def _get_invoice_proforma_pdf_report_filename(self):
        """A confirmed invoice is the real one, so its file is not called proforma."""
        if self.state == "posted":
            return self._get_invoice_report_filename()
        return super()._get_invoice_proforma_pdf_report_filename()
