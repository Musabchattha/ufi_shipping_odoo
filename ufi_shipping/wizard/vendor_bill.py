from dateutil.relativedelta import relativedelta
from markupsafe import Markup, escape

from odoo import api, fields, models
from odoo.exceptions import UserError

from ..models.features import _billed_trip_ids, _billed_vehicle_ids


def _last_month():
    first = fields.Date.today().replace(day=1)
    return first - relativedelta(months=1), first - relativedelta(days=1)


class UfiVendorBillWizard(models.TransientModel):
    """One draft vendor bill for a vendor's work in a period (their monthly statement): one line per
    inspection, repair or trip, with the car, the agreed fee and the right cost account."""
    _name = "ufi.vendor.bill.wizard"
    _description = "Create a vendor bill from work done"

    kind = fields.Selection([("inspection", "Inspections"), ("repair", "Repairs (workshop)"),
                             ("transport", "Trips and drayage (transport vendor)")],
                            "Work", required=True, default="inspection")
    vendor_id = fields.Many2one("res.partner", "Vendor", required=True)
    date_from = fields.Date("From", required=True, default=lambda self: _last_month()[0])
    date_to = fields.Date("To", required=True, default=fields.Date.context_today,
                          help="Up to today by default, so work done this month is offered too.")
    vendor_ref = fields.Char("Their statement / invoice number")
    preview_html = fields.Html(compute="_compute_preview", sanitize=False)
    total = fields.Monetary(compute="_compute_preview", currency_field="currency_id")
    item_count = fields.Integer(compute="_compute_preview")
    currency_id = fields.Many2one("res.currency", default=lambda self: self.env.company.currency_id)

    @api.onchange("kind")
    def _onchange_kind(self):
        self.vendor_id = False

    def _items(self):
        """(label, service type, amount, car, trip) not billed yet."""
        self.ensure_one()
        env, items = self.env, []
        if not self.vendor_id:
            return items
        if self.kind == "inspection":
            billed = _billed_vehicle_ids(env, "inspection")
            for insp in env["ufi.inspection"].search([
                    ("inspection_company_id", "=", self.vendor_id.id), ("result", "!=", "pending"),
                    ("date", ">=", self.date_from), ("date", "<=", self.date_to), ("vendor_fee", ">", 0)],
                    order="date, id"):
                if insp.vehicle_id.id not in billed:
                    items.append((f"{insp.display_name} ({insp.date})", "inspection", insp.vendor_fee,
                                  insp.vehicle_id, None))
        elif self.kind == "repair":
            billed = _billed_vehicle_ids(env, "repair")
            end = fields.Datetime.to_datetime(self.date_to) + relativedelta(days=1)
            for rep in env["ufi.repair"].search([
                    ("workshop_id", "=", self.vendor_id.id), ("state", "=", "done"), ("expected_cost", ">", 0),
                    ("write_date", ">=", fields.Datetime.to_datetime(self.date_from)), ("write_date", "<", end)]):
                if rep.vehicle_id.id not in billed:
                    items.append((f"Repair {rep.name} {rep.vehicle_id.chassis_number}", "repair",
                                  rep.expected_cost, rep.vehicle_id, None))
        else:
            billed = _billed_trip_ids(env)
            end = fields.Datetime.to_datetime(self.date_to) + relativedelta(days=1)
            for trip in env["ufi.trip"].search([
                    ("vendor_id", "=", self.vendor_id.id), ("state", "in", ("delivered", "done")),
                    ("date_start", ">=", fields.Datetime.to_datetime(self.date_from)), ("date_start", "<", end)],
                    order="date_start"):
                if trip.id in billed:
                    continue
                stype = "drayage" if trip.trip_type == "drayage" else "transport"
                for label, amount, booking in trip._vendor_cost_items():
                    items.append((label, stype, amount, None, trip, booking))
        return items

    @api.depends("kind", "vendor_id", "date_from", "date_to")
    def _compute_preview(self):
        for rec in self:
            items = rec._items()
            rec.item_count = len(items)
            rec.total = sum(i[2] for i in items)
            if not rec.vendor_id:
                rec.preview_html = Markup('<p class="text-muted">Choose the vendor.</p>')
            elif not items:
                rec.preview_html = Markup('<p class="text-muted">Nothing to bill: no finished work for this vendor '
                                          'in these dates, or it is already on a posted bill.</p>')
            else:
                rows = Markup("").join(
                    Markup("<tr><td>%s</td><td class='text-end'>%s</td></tr>") % (
                        escape(label), f"{amount:,.2f}") for label, _s, amount, *_rest in items)
                rec.preview_html = Markup("<table class='table table-sm mb-0'><tbody>%s</tbody></table>") % rows

    def action_create(self):
        self.ensure_one()
        items = self._items()
        if not items:
            raise UserError("Nothing to bill for this vendor in these dates.")
        Charge = self.env["ufi.charge"]
        journal = self.env["account.journal"].search([("type", "=", "purchase"),
                                                      ("company_id", "=", self.env.company.id)], limit=1)
        lines = []
        for label, stype, amount, car, trip, *rest in items:
            booking = rest[0] if rest else self.env["ufi.booking"]
            account = booking._drayage_cost_account()
            lines.append((0, 0, {
                **({"account_id": account.id} if account else {}), "ufi_booking_id": booking.id,
                "product_id": Charge._find_product(stype).id, "name": label, "quantity": 1, "price_unit": amount,
                "ufi_vehicle_id": car.id if car else False, "ufi_trip_id": trip.id if trip else False}))
        bill = self.env["account.move"].create({
            "move_type": "in_invoice", "partner_id": self.vendor_id.id, "journal_id": journal.id,
            "ref": self.vendor_ref or f"{dict(self._fields['kind'].selection)[self.kind]} "
                                      f"{self.date_from} to {self.date_to}",
            "invoice_line_ids": lines})
        return {"type": "ir.actions.act_window", "res_model": "account.move", "res_id": bill.id,
                "views": [[False, "form"]], "name": "Vendor bill"}
