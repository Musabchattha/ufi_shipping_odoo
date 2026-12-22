"""5. Invoice and B/L: carrier bill and WIP, one invoice per customer, master and house B/L, closing."""
from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError

from .booking import PAID_STATES


class UfiBookingMoney(models.Model):
    _inherit = "ufi.booking"

    money_state = fields.Selection([("waiting", "Not loaded yet"), ("to_invoice", "To Invoice"),
                                    ("invoiced", "Invoiced"), ("paid", "Paid"), ("released", "B/L Released")],
                                   "Invoice status", compute="_compute_money", compute_sudo=True)
    carrier_bill_total = fields.Monetary("Carrier bill amount", compute="_compute_money", compute_sudo=True,
                                         currency_field="currency_id")
    moved_to_cars = fields.Monetary("Moved to loaded cars", compute="_compute_money", compute_sudo=True,
                                    currency_field="currency_id")
    unused_space_cost = fields.Monetary("Unused space (loss)", compute="_compute_money", compute_sudo=True,
                                        currency_field="currency_id")
    customers_html = fields.Html("Customer summary", compute="_compute_money", compute_sudo=True, sanitize=False)
    price_missing = fields.Char("Customers without a freight price", compute="_compute_money", compute_sudo=True)
    shipping_lines_pending = fields.Boolean(compute="_compute_money", compute_sudo=True)

    def _compute_money(self):
        for rec in self:
            c = rec.company_id
            lines = rec.move_line_ids.filtered(lambda l: l.parent_state == "posted") if rec.id else \
                self.env["account.move.line"]
            wip = c.ufi_wip_account_id
            rec.carrier_bill_total = sum(lines.filtered(
                lambda l: l.account_id == wip and l.move_id.move_type in ("in_invoice", "in_refund")).mapped("balance"))
            rec.moved_to_cars = sum(lines.filtered(
                lambda l: l.move_id in rec.wip_move_ids and l.ufi_vehicle_id and l.account_id != wip).mapped("balance"))
            rec.unused_space_cost = sum(lines.filtered(
                lambda l: c.ufi_unrecovered_account_id and l.account_id == c.ufi_unrecovered_account_id
            ).mapped("balance"))
            loaded = rec.vehicle_ids.filtered("loaded")
            partners = loaded.partner_id | rec.customer_line_ids.partner_id
            priced = rec.customer_line_ids.partner_id
            missing = loaded.partner_id - priced
            rec.price_missing = ", ".join(missing.mapped("name")) or False
            rec.shipping_lines_pending = bool(rec.state in ("closed", "shipped") and rec.customer_line_ids.filtered(
                lambda l: not l.charges_created))
            invoices = rec._customer_invoices() if rec.id else self.env["account.move"]
            charges = rec.charge_ids | loaded.charge_ids if rec.id else self.env["ufi.charge"]
            rows = []
            for partner in partners:
                cars = loaded.filtered(lambda v: v.partner_id == partner)
                waiting = charges.filtered(lambda ch: ch.partner_id == partner and ch.state == "to_invoice")
                pinv = invoices.filtered(lambda m: m.partner_id.commercial_partner_id == partner.commercial_partner_id)
                if partner in missing:
                    label, tone = "Price missing", "danger"
                elif waiting or not pinv:
                    label, tone = "To Invoice", "warning"
                elif all(m.payment_state in PAID_STATES for m in pinv):
                    label, tone = "Paid", "success"
                else:
                    label, tone = "Invoiced", "info"
                boxes = ", ".join(sorted(set(cars.container_id.mapped("name"))))
                rows.append(Markup(
                    "<tr><td>%s</td><td class='text-end'>%s</td><td>%s</td><td class='text-end'>%s</td>"
                    "<td><span class='badge rounded-pill text-bg-%s'>%s</span></td></tr>") % (
                    partner.name, len(cars), boxes or "-", f"{sum(waiting.mapped('amount')):,.0f}", tone, label))
            rec.customers_html = Markup(
                "<table class='table table-sm o_ufi_proc_table mb-0'><thead><tr><th>Customer</th>"
                "<th class='text-end'>Cars</th><th>Container</th><th class='text-end'>Waiting to invoice</th>"
                "<th>Invoice</th></tr></thead><tbody>%s</tbody></table>") % Markup("").join(rows) if rows else False
            if not loaded:
                rec.money_state = "waiting"
            elif rec.bl_released:
                rec.money_state = "released"
            elif missing or charges.filtered(lambda ch: ch.state == "to_invoice") or not invoices:
                rec.money_state = "to_invoice"
            elif all(m.payment_state in PAID_STATES for m in invoices):
                rec.money_state = "paid"
            else:
                rec.money_state = "invoiced"

    def action_create_shipping_lines(self):
        """Prices typed after the loading was closed: make their lines to invoice now."""
        for rec in self:
            if rec.state not in ("closed", "shipped"):
                raise UserError("Lines to invoice are made when the loading is closed (all containers sealed).")
            rec._create_shipping_charges()
        return True

    def action_done(self):
        for rec in self:
            if rec.booking_type == "container" and rec.state == "shipped" and rec.wip_balance \
                    and not rec.currency_id.is_zero(rec.wip_balance):
                raise UserError(f"{rec.name} cannot be closed yet: {rec.wip_balance:,.0f} is still held in WIP.")
            if rec.price_missing:
                raise UserError(f"{rec.name} cannot be closed yet: no freight price for {rec.price_missing}. "
                                "Add the price in Invoice and B/L.")
        return super().action_done()


class UfiChargeServiceFee(models.Model):
    """5.5 Several services printed as one 'Container Service Fee' line, when a setting asks for it."""
    _inherit = "ufi.charge"

    def action_create_invoices(self):
        action = super().action_create_invoices()
        products = self.env.company.ufi_service_fee_product_ids
        if products:
            moves = self.invoice_id.filtered(lambda m: m.state == "draft")
            moves._ufi_merge_service_fee(products)
        return action


class AccountMoveServiceFee(models.Model):
    _inherit = "account.move"

    def _ufi_merge_service_fee(self, products):
        """Lines of the chosen services, per car, become one line, only when the account and the taxes are
        the same (a mixed tax cannot be on one line). The lines to invoice keep each amount for reports."""
        for move in self:
            groups = {}
            for line in move.invoice_line_ids.filtered(lambda l: l.product_id in products and l.display_type == "product"):
                key = (line.ufi_vehicle_id.id, line.ufi_booking_id.id, line.account_id.id,
                       tuple(sorted(line.tax_ids.ids)))
                groups.setdefault(key, self.env["account.move.line"])
                groups[key] |= line
            for lines in groups.values():
                if len(lines) < 2:
                    continue
                keep, rest = lines[0], lines[1:]
                charges = lines.ufi_charge_ids
                parts = ", ".join(f"{l.product_id.name} {l.price_subtotal:,.0f}" for l in lines)
                total = sum(lines.mapped("price_subtotal"))
                keep.write({"name": "Container Service Fee", "quantity": 1, "price_unit": total})
                charges.write({"invoice_line_id": keep.id})
                move.message_post(body=f"Container Service Fee {total:,.0f} = {parts}.")
                move.write({"invoice_line_ids": [(2, line.id) for line in rest]})
