"""Features from the developer plan that had no screen yet: month-end accruals (P1.6), bill matching
for repairs (P1.5), recycle fee refunds (treatment to confirm) and group loans (P1.10)."""
from dateutil.relativedelta import relativedelta
from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError

from .master import is_positive_search

BILL_TYPES = ("in_invoice", "in_refund")


def _billed_vehicle_ids(env, service_type):
    lines = env["account.move.line"].sudo().search([
        ("ufi_vehicle_id", "!=", False), ("parent_state", "=", "posted"), ("move_id.move_type", "in", BILL_TYPES),
        ("product_id.ufi_service_type", "=", service_type)])
    return set(lines.ufi_vehicle_id.ids)


def _billed_trip_ids(env):
    lines = env["account.move.line"].sudo().search([
        ("ufi_trip_id", "!=", False), ("parent_state", "=", "posted"), ("move_id.move_type", "in", BILL_TYPES)])
    return set(lines.ufi_trip_id.ids)


class UfiRepairBilling(models.Model):
    _inherit = "ufi.repair"

    vendor_billed = fields.Boolean("Matched to a vendor bill", compute="_compute_vendor_billed",
                                   search="_search_vendor_billed")

    def _compute_vendor_billed(self):
        billed = _billed_vehicle_ids(self.env, "repair") if self else set()
        for rec in self:
            rec.vendor_billed = rec.vehicle_id.id in billed

    def _search_vendor_billed(self, operator, value):
        billed = list(_billed_vehicle_ids(self.env, "repair"))
        return [("vehicle_id", "in" if is_positive_search(operator, value) else "not in", billed)]


class UfiVehicleRecycle(models.Model):
    _inherit = "ufi.vehicle"

    recycle_fee = fields.Monetary("Recycle fee paid", currency_field="currency_id", tracking=True,
                                  help="Japanese recycling fee paid with the car. Refunded after export.")
    recycle_refund_state = fields.Selection(
        [("none", "Not applicable"), ("to_claim", "To claim"), ("claimed", "Claimed"), ("received", "Refund received")],
        "Recycle refund", default="none", tracking=True,
        help="How the refund is booked (customer or UFI income) is still to confirm, so this only tracks it.")
    recycle_claim_date = fields.Date("Refund claimed on")
    recycle_refund_date = fields.Date("Refund received on")
    recycle_refund_amount = fields.Monetary("Refund received", currency_field="currency_id")


class UfiAccrualWizard(models.TransientModel):
    """Month-end: costs of finished work with no vendor bill yet are booked as accrued costs
    (Dr cost 500xxx / Cr Accrued costs) on the last day of the month, and reversed on the 1st (P1.6).
    The entries are created as drafts so Accounts can check them before posting."""
    _name = "ufi.accrual.wizard"
    _description = "Month-end accruals"

    date = fields.Date("Accrue up to (month end)", required=True,
                       default=lambda self: fields.Date.context_today(self).replace(day=1) - relativedelta(days=1))
    journal_id = fields.Many2one("account.journal", "Journal", required=True, domain=[("type", "=", "general")],
                                 default=lambda self: self.env.company.ufi_wip_journal_id)
    accrued_account_id = fields.Many2one("account.account", "Accrued costs account", required=True,
                                         default=lambda self: self.env.company.ufi_accrued_cost_account_id)
    preview_html = fields.Html(compute="_compute_preview", sanitize=False)
    total = fields.Monetary(compute="_compute_preview", currency_field="currency_id")
    item_count = fields.Integer(compute="_compute_preview")
    currency_id = fields.Many2one(related="journal_id.company_id.currency_id")

    def _expense_account(self, service_type):
        product = self.env["ufi.charge"]._find_product(service_type)
        tmpl = product.product_tmpl_id
        return tmpl._get_product_accounts()["expense"] if tmpl else self.env["account.account"]

    def _items(self):
        """(description, service type, amount, car, trip) for each unbilled cost up to the date."""
        self.ensure_one()
        env, items = self.env, []
        company = self.journal_id.company_id or env.company
        mine = [("vehicle_id.company_id", "in", [company.id, False])]
        billed_insp = _billed_vehicle_ids(env, "inspection")
        for insp in env["ufi.inspection"].search([("result", "!=", "pending"), ("date", "<=", self.date),
                                                  ("vendor_fee", ">", 0)] + mine):
            if insp.vehicle_id.id not in billed_insp:
                items.append((f"Inspection {insp.inspection_company_id.name} {insp.vehicle_id.chassis_number}",
                              "inspection", insp.vendor_fee, insp.vehicle_id, None))
        billed_rep = _billed_vehicle_ids(env, "repair")
        for rep in env["ufi.repair"].search([("state", "=", "done"), ("expected_cost", ">", 0)] + mine):
            if rep.vehicle_id.id not in billed_rep and (rep.write_date.date() <= self.date):
                items.append((f"Repair {rep.name} {rep.vehicle_id.chassis_number}", "repair", rep.expected_cost,
                              rep.vehicle_id, None))
        billed_trips = _billed_trip_ids(env)
        end = fields.Datetime.to_datetime(self.date) + relativedelta(days=1)
        for trip in env["ufi.trip"].search([("state", "in", ("delivered", "done")), ("date_start", "<", end),
                                            ("operator", "=", "vendor"), ("company_id", "=", company.id)]):
            if trip.id in billed_trips:
                continue
            stype = "drayage" if trip.trip_type == "drayage" else "transport"
            for label, amount, booking in trip._vendor_cost_items():
                items.append((f"{label} {trip.vendor_id.name or ''}".strip(), stype, amount, None, trip, booking))
        return items

    @api.depends("date")
    def _compute_preview(self):
        for rec in self:
            items = rec._items() if rec.date else []
            rec.total = sum(i[2] for i in items)
            rec.item_count = len(items)
            rows = Markup("").join(
                Markup("<tr><td>%s</td><td class='text-end'>%s</td></tr>") % (i[0], f"{i[2]:,.0f}") for i in items)
            rec.preview_html = Markup(
                "<table class='table table-sm'><thead><tr><th>Cost without a vendor bill</th>"
                "<th class='text-end'>Amount</th></tr></thead><tbody>%s</tbody></table>") % rows if items else \
                Markup("<p class='text-muted'>Every finished cost already has a vendor bill. Nothing to accrue.</p>")

    def action_create(self):
        self.ensure_one()
        items = self._items()
        if not items:
            raise UserError("Nothing to accrue for this date.")
        lines = []
        for name, stype, amount, car, trip, *rest in items:
            booking = rest[0] if rest else self.env["ufi.booking"]
            # drayage of a container that is still filling is not a cost yet: it waits in WIP like its bill will
            if booking and booking.state in ("draft", "open", "vanning"):
                account = booking._drayage_cost_account()
            else:
                account = self._expense_account(stype)
            if not account:
                raise UserError(f"Set the expense account on the '{stype}' service product first (UFI Settings > Service products).")
            lines.append((0, 0, {"name": name, "account_id": account.id, "debit": amount, "credit": 0.0,
                                 "ufi_vehicle_id": car.id if car else False, "ufi_trip_id": trip.id if trip else False, "ufi_booking_id": booking.id}))
        total = sum(i[2] for i in items)
        lines.append((0, 0, {"name": "Accrued costs", "account_id": self.accrued_account_id.id,
                             "debit": 0.0, "credit": total}))
        Move = self.env["account.move"]
        ref = f"UFI accruals {self.date}"
        accrual = Move.create({"move_type": "entry", "journal_id": self.journal_id.id, "date": self.date,
                               "ref": ref, "line_ids": lines})
        reverse_lines = [(0, 0, dict(vals, debit=vals["credit"], credit=vals["debit"])) for _c, _i, vals in lines]
        reversal = Move.create({"move_type": "entry", "journal_id": self.journal_id.id,
                                "date": self.date + relativedelta(days=1),
                                "ref": f"Reversal of {ref}", "line_ids": reverse_lines})
        return {"type": "ir.actions.act_window", "name": "Accrual entries (draft)", "res_model": "account.move",
                "view_mode": "list,form", "domain": [("id", "in", (accrual | reversal).ids)]}
