"""Customer B/L (house B/L): the one UFI gives a customer, for that customer's cars only.

The shipping line gives UFI one master B/L for the container(s) (bl.py). Under it UFI gives each customer a
B/L with UFI's own number. It is held until that customer has paid, whatever the other customers in the same
container do. One customer can have several, for example one per car when each car goes to another buyer.
"""
from odoo import api, fields, models
from odoo.exceptions import UserError

from .booking import PAID_STATES


class UfiHouseBl(models.Model):
    _name = "ufi.house.bl"
    _description = "Customer B/L"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "id desc"

    name = fields.Char("B/L number", required=True, copy=False, tracking=True, default="New",
                       help="UFI's own number. It is given by itself.")
    master_id = fields.Many2one("ufi.bl", "Master B/L", required=True, ondelete="cascade", index=True,
                                help="The shipping line's B/L that covers the container(s).")
    partner_id = fields.Many2one("res.partner", "Customer", required=True, index=True, tracking=True)
    state = fields.Selection([("draft", "Draft"), ("issued", "Held until paid"), ("released", "Released"),
                              ("cancel", "Cancelled")], default="draft", required=True, tracking=True, index=True,
                             copy=False)
    vehicle_ids = fields.One2many("ufi.vehicle", "house_bl_id", "Cars", copy=False)
    car_count = fields.Integer("Car count", compute="_compute_cars")
    container_list = fields.Char("Container", compute="_compute_cars")

    shipper_id = fields.Many2one("res.partner", "Shipper", compute="_compute_parties", store=True, readonly=False,
                                 tracking=True, help="Who sends the cars: the customer when they are in Japan, "
                                                     "otherwise UFI. Change it if needed.")
    consignee_id = fields.Many2one("res.partner", "Consignee", compute="_compute_parties", store=True,
                                   readonly=False, tracking=True,
                                   help="Who receives the cars at destination. Change it when the customer's "
                                        "buyer receives them.")
    notify_party = fields.Text("Notify party", default="Same as consignee")
    bl_type = fields.Selection([("original", "Original B/L (paper)"), ("telex", "Telex release (surrendered)"),
                                ("seaway", "Sea waybill")], "Type", default="original", required=True, tracking=True,
                               help="Original: the customer needs the signed paper to collect the cars. "
                                    "Telex release: no paper is sent, UFI tells its agent to hand over the cars. "
                                    "Sea waybill: the named consignee collects without a paper.")
    original_count = fields.Integer("Number of originals", default=3)
    freight_term = fields.Selection([("prepaid", "Freight prepaid"), ("collect", "Freight collect")], "Freight",
                                    default="prepaid", required=True)
    place_receipt = fields.Char("Place of receipt")
    place_delivery = fields.Char("Place of delivery")
    remarks = fields.Text("Remarks printed on the B/L")

    carrier_id = fields.Many2one(related="master_id.carrier_id", string="Shipping line")
    vessel_id = fields.Many2one(related="master_id.vessel_id")
    voyage = fields.Char(related="master_id.voyage")
    pol_id = fields.Many2one(related="master_id.pol_id")
    pod_id = fields.Many2one(related="master_id.pod_id", store=True)

    issue_date = fields.Date(readonly=True, copy=False)
    release_date = fields.Date(readonly=True, copy=False)
    released_early_by = fields.Many2one("res.users", "Early release approved by", readonly=True, copy=False)

    invoice_ids = fields.Many2many("account.move", string="Customer invoices", compute="_compute_payment", compute_sudo=True)
    amount_due = fields.Monetary("Still to pay", compute="_compute_payment", compute_sudo=True, currency_field="currency_id")
    to_invoice_amount = fields.Monetary("Waiting to be invoiced", compute="_compute_payment", compute_sudo=True,
                                        currency_field="currency_id")
    paid = fields.Boolean("Fully paid", compute="_compute_payment", compute_sudo=True)
    next_step = fields.Char(compute="_compute_payment", compute_sudo=True)
    company_id = fields.Many2one(related="master_id.company_id", store=True)
    currency_id = fields.Many2one(related="company_id.currency_id")

    _name_uniq = models.Constraint("UNIQUE(name, company_id)", "This B/L number already exists.")

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("name", "New") == "New":
                vals["name"] = self.env["ir.sequence"].next_by_code("ufi.house.bl")
        return super().create(vals_list)

    # ------------------------------------------------------------------
    @api.depends("vehicle_ids", "vehicle_ids.container_number")
    def _compute_cars(self):
        for rec in self:
            rec.car_count = len(rec.vehicle_ids)
            rec.container_list = ", ".join(sorted({c for c in rec.vehicle_ids.mapped("container_number") if c})) or False

    @api.depends("partner_id", "master_id")
    def _compute_parties(self):
        for rec in self:
            ufi = (rec.company_id or self.env.company).partner_id
            at_home = rec.partner_id.country_id and rec.partner_id.country_id == ufi.country_id
            rec.shipper_id = rec.shipper_id or (rec.partner_id if at_home else ufi)
            rec.consignee_id = rec.consignee_id or rec.partner_id

    def _bookings(self):
        self.ensure_one()
        return self.vehicle_ids.booking_id

    @api.depends("vehicle_ids", "vehicle_ids.booking_id", "partner_id", "state", "master_id.state")
    def _compute_payment(self):
        for rec in self:
            bookings = rec._bookings()
            invoices = bookings._ufi_customer_invoices(rec.partner_id)
            waiting = bookings._ufi_customer_waiting(rec.partner_id)
            posted = invoices.filtered(lambda m: m.state == "posted")
            rec.invoice_ids = invoices
            rec.amount_due = sum(posted.mapped("amount_residual"))
            rec.to_invoice_amount = sum(waiting.mapped("amount"))
            rec.paid = bool(posted) and not waiting and not invoices.filtered(lambda m: m.state == "draft") \
                and all(m.payment_state in PAID_STATES for m in posted)
            if rec.state == "draft":
                step = ("Check the shipper and consignee. You can print a draft for the customer to check."
                        if rec.master_id.state == "draft" else "Check the details, then press Issue B/L.")
            elif rec.state == "issued" and rec.to_invoice_amount:
                step = "Invoice this customer first, then wait for payment."
            elif rec.state == "issued" and not rec.paid:
                step = "Held until this customer pays. Check the shipper and consignee meanwhile."
            elif rec.state == "issued":
                step = "This customer has paid. Press Release B/L, then print it."
            elif rec.state == "released" and rec.bl_type == "original":
                step = "Print the originals, sign them and send them to the customer."
            elif rec.state == "released" and rec.bl_type == "telex":
                step = "Tell the agent at destination to hand over the cars without a paper B/L."
            else:
                step = False
            rec.next_step = step

    # ------------------------------------------------------------------
    def _tell_customer(self, text):
        for rec in self:
            notify = rec.partner_id.email and any(rec._bookings().mapped("notify_customers")) \
                and not self.env.context.get("ufi_no_notify")
            if notify:
                rec.message_post(body=text % rec.name, partner_ids=rec.partner_id.ids,
                                 message_type="comment", subtype_xmlid="mail.mt_comment")
            else:
                rec.message_post(body=text % rec.name)

    def action_issue(self):
        for rec in self:
            if rec.state != "draft":
                continue
            if rec.master_id.state not in ("issued", "released"):
                raise UserError(f"Master B/L {rec.master_id.name} is not received yet.")
            if not rec.vehicle_ids:
                raise UserError(f"B/L {rec.name} has no cars.")
            rec.write({"state": "issued", "issue_date": fields.Date.context_today(rec)})
            rec.sudo().vehicle_ids.write({"bl_number": rec.name})
            rec._tell_customer("Your bill of lading %s is ready.")
        return True

    def action_release(self):
        """Only for a customer who has paid everything."""
        for rec in self:
            if rec.state != "issued":
                raise UserError(f"B/L {rec.name} is not waiting to be released.")
            if not rec.paid:
                raise UserError(f"{rec.partner_id.name} has not paid every invoice yet. The operator or a UFI "
                                "administrator can press Release early.")
        self._release()
        return True

    def action_release_early(self):
        """Before full payment: the operator or an administrator only, and the name is recorded."""
        if not (self.env.user.has_group("ufi_shipping.group_ufi_admin")
                or self.env.user.has_group("ufi_shipping.group_ufi_operator")):
            raise UserError("The operator or a UFI administrator must approve an early release.")
        for rec in self:
            if rec.state != "issued":
                raise UserError(f"B/L {rec.name} is not waiting to be released.")
            if not rec.paid:
                rec.released_early_by = self.env.user
                rec._bookings().write({"bl_release_approved_by": self.env.user.id})
                rec.message_post(body=f"Released before full payment, approved by {self.env.user.name}.")
        self._release()
        return True

    def _release(self):
        for rec in self:
            rec.write({"state": "released", "release_date": fields.Date.context_today(rec)})
            rec._tell_customer("Your bill of lading %s is released.")
        self.master_id._sync_bookings()

    def action_draft(self):
        if self.filtered(lambda h: h.state != "issued"):
            raise UserError("Only a B/L that is still held can go back to draft.")
        self.write({"state": "draft", "issue_date": False})

    def action_cancel(self):
        if self.filtered(lambda h: h.state == "released"):
            raise UserError("A B/L that is already released to the customer cannot be cancelled.")
        for rec in self:
            if rec.vehicle_ids:
                rec.message_post(body="Cancelled. Cars that were on it: "
                                      + ", ".join(rec.vehicle_ids.mapped("chassis_number")))
            rec.sudo().vehicle_ids.write({"house_bl_id": False, "bl_number": False})
        self.write({"state": "cancel"})

    def action_split(self):
        """One B/L per car, for a customer whose cars go to different buyers."""
        self.ensure_one()
        if self.state not in ("draft", "issued") or len(self.vehicle_ids) < 2:
            raise UserError("Only a B/L with several cars that is not released yet can be split.")
        houses = self
        for car in self.vehicle_ids[1:]:
            house = self.copy()
            car.sudo().write({"house_bl_id": house.id, "bl_number": house.name if self.state == "issued" else False})
            if self.state == "issued":
                house.write({"state": "issued", "issue_date": self.issue_date})
            houses |= house
        return {"type": "ir.actions.act_window", "name": f"B/Ls for {self.partner_id.name}",
                "res_model": "ufi.house.bl", "view_mode": "list,form", "domain": [("id", "in", houses.ids)]}

    def action_open_invoices(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "name": f"Invoices for B/L {self.name}", "res_model": "account.move",
                "view_mode": "list,form", "domain": [("id", "in", self.invoice_ids.ids)]}

    # print ---------------------------------------------------------------
    def action_print(self):
        return self.env.ref("ufi_shipping.action_report_house_bl").report_action(self)

    def _print_copies(self):
        """The pages to print. Until it is released, only a page that nobody can use to collect the cars."""
        self.ensure_one()
        if self.state == "released":
            if self.bl_type == "telex":
                return ["SURRENDERED - TELEX RELEASE"]
            if self.bl_type == "seaway":
                return ["NON-NEGOTIABLE SEA WAYBILL"]
            count = max(self.original_count, 1)
            return [f"ORIGINAL {n} of {count}" for n in range(1, count + 1)] + ["COPY - NON-NEGOTIABLE"]
        return {"draft": ["DRAFT - FOR CHECKING ONLY"], "cancel": ["CANCELLED"]}.get(
            self.state, ["COPY - NOT RELEASED"])

    def _print_containers(self):
        """Containers of this customer's cars: (container, cars, other customers' cars are in it too)."""
        self.ensure_one()
        return [(box, self.vehicle_ids.filtered(lambda c: c.container_id == box),
                 bool(box.sudo().vehicle_ids.filtered("loaded") - self.vehicle_ids))
                for box in self.vehicle_ids.container_id]
