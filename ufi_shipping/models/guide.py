"""The container booking guide: the whole life of one container on one screen, in six steps.

1 Book  2 Carrier bill (to WIP)  3 Empty container to the yard  4 Load cars (WIP -> cost per car)
5 Back to port and sail (unused space -> cost)  6 Invoice customers and release the B/L (revenue, profit)

Each step says in plain words what to do, shows the one button to press, and has a "Money" line that
says what was posted in accounting, with links to the entries.
"""
from markupsafe import Markup, escape

from odoo import api, fields, models
from odoo.exceptions import UserError

STEPS = [
    (1, "Book the container", "fa-cube",
     "Choose the shipping line and port, and type their booking number. One number can cover several containers. "
     "No customer or car is needed yet."),
    (2, "Carrier bill", "fa-file-text-o",
     "Record the shipping line's bill. Its cost waits in WIP (shipment costs in progress), not in cost yet."),
    (3, "Empty containers to the yard", "fa-truck",
     "Drayage: the truck brings each empty container from the depot to the yard."),
    (4, "Load the cars", "fa-car",
     "Add cars until the cut-off, scan each car into its container, type the container and seal numbers, "
     "then close. Need more space? Press Add a container."),
    (5, "B/L and sail", "fa-ship",
     "When customs has cleared the export papers, type the shipping line's master B/L number and press "
     "Master B/L received. Each customer then gets a B/L for their own cars. "
     "Press Sailed when the vessel leaves."),
    (6, "Invoice customers and release their B/Ls", "fa-handshake-o",
     "Press Invoice customers: every customer gets one confirmed invoice. When a customer has paid, release "
     "that customer's B/L, "
     "then close the booking when the cars have arrived."),
]
RORO_TEXT = {
    1: ("Book the RoRo sailing", "Reserve space for the cars on a RoRo vessel. No customer or car is needed yet."),
    4: ("Hand the cars in at the terminal",
        "Add the cars, drive them to the RoRo terminal, type each terminal receipt, then press Cars at terminal."),
    5: ("B/L and sail", "When customs has cleared the export papers, type the shipping line's master B/L number and press "
     "Master B/L received. Each customer then gets a B/L for their own cars. "
                        "Press Sailed when the vessel leaves."),
}
RORO_STEP3 = ("RoRo has no container. Drive the cars to the RoRo terminal and get a receipt for each.")
STATUS_LABEL = {"done": "Done", "now": "Do this now", "todo": "Later", "skip": "Not needed",
                "late": "Still to do", "wait": "When their invoice arrives"}


def _a(move, label=None):
    return Markup('<a href="/odoo/account.move/%s">%s</a>') % (
        move.id, label or (move.name if move.name and move.name != "/" else "draft invoice"))


class UfiBookingGuide(models.Model):
    _inherit = "ufi.booking"

    guide_bar_html = fields.Html("Steps", compute="_compute_guide", sanitize=False)
    guide_h1 = fields.Html(compute="_compute_guide", sanitize=False)
    guide_h2 = fields.Html(compute="_compute_guide", sanitize=False)
    guide_h3 = fields.Html(compute="_compute_guide", sanitize=False)
    guide_h4 = fields.Html(compute="_compute_guide", sanitize=False)
    guide_h5 = fields.Html(compute="_compute_guide", sanitize=False)
    guide_h6 = fields.Html(compute="_compute_guide", sanitize=False)
    guide_current = fields.Integer("Current step", compute="_compute_guide")
    guide_bill_state = fields.Selection([("none", "No bill"), ("draft", "Draft"), ("posted", "Posted")],
                                        compute="_compute_guide")
    guide_leg2_done = fields.Boolean(compute="_compute_guide")
    guide_setup_missing = fields.Boolean(compute="_compute_guide")
    guide_draft_invoices = fields.Integer(compute="_compute_guide")

    # ------------------------------------------------------------------
    def _guide_status(self):
        """Done flags per step, and the step to do now."""
        self.ensure_one()
        bill = self._guide_bill()
        container = self.booking_type == "container"
        done = {
            1: self.state not in ("draft", "cancel"),
            2: bool(bill and bill.state == "posted"),
            3: self.all_empty_arrived,
            4: self.state in ("closed", "shipped", "done"),
            5: self.state == "done" or (self.state == "shipped" and self.bl_issued),
            6: self.state == "done",
        }
        if not container or (not done[3] and (done[4] or (self.container_count < 2 and self.loaded_count))):
            done[3] = None  # not needed (RoRo, or loaded without recording the empty container)
        last_done = max([n for n in done if done[n]] or [0])
        status = {}
        current = 0
        for n in range(1, 7):
            if done[n] is None:
                status[n] = "skip"
            elif done[n]:
                status[n] = "done"
            elif n == 2 and self.state in ("open", "vanning"):
                status[n] = "wait"  # the shipping line's invoice comes in its own time; it does not stop the work
            elif n < last_done:
                status[n] = "late"  # left behind: still to do, while later steps went ahead
            elif not current:
                status[n] = "now"
                current = n
            else:
                status[n] = "todo"
        return status, current or 7

    def _guide_bill(self):
        self.ensure_one()
        if not self.id:
            return self.env["account.move"]
        return self.sudo().move_line_ids.move_id.filtered(
            lambda m: m.move_type == "in_invoice" and m.state != "cancel" and m.partner_id == self.carrier_id)[:1]

    @api.depends("state", "booking_type", "carrier_id", "carrier_reference", "cutoff", "carrier_cost", "max_cars",
                 "vehicle_ids.loaded", "container_out_date", "container_return_date", "export_papers_done",
                 "bl_number", "bl_issued", "bl_released", "bl_ids.state", "bl_ids.booking_ids", "vehicle_ids.house_bl_id.state", "move_line_ids", "wip_move_ids", "drayage_leg_ids",
                 "drayage_leg_ids.state", "drayage_leg_ids.trip_id.state", "charge_ids.state", "customer_free_days",
                 "container_ids", "container_ids.max_cars", "container_ids.loaded_count",
                 "container_ids.empty_in_date", "container_ids.returned_date")
    def _compute_guide(self):
        can_money = self.env["account.move"].has_access("read")
        for rec in self:
            status, current = rec._guide_status()
            bill = rec._guide_bill()
            rec.guide_bill_state = "none" if not bill else ("posted" if bill.state == "posted" else "draft")
            rec.guide_leg2_done = bool(rec.sudo()._drayage_legs("2_loaded").filtered(lambda l: l.state == "done"))
            rec.guide_current = current
            rec.guide_draft_invoices = len(rec.sudo()._ui_moves().filtered(
                lambda m: m.move_type == "out_invoice" and m.state == "draft")) if rec.id else 0
            c = rec.company_id
            rec.guide_setup_missing = not (rec._wip_accounts_ok() and c.ufi_unrecovered_account_id)
            rec.guide_bar_html = rec._guide_bar(status)
            for n, title, icon, text in STEPS:
                if rec.booking_type != "container" and n in RORO_TEXT:
                    title, text = RORO_TEXT[n]
                if n == 3 and rec.booking_type != "container":
                    text = RORO_STEP3
                detail = rec._guide_detail(n)
                money = rec._guide_money(n, bill) if can_money else Markup(
                    "Accounting entries are shown to the Accounts team.")
                rec[f"guide_h{n}"] = rec._guide_head(n, title, icon, text, detail, money, status[n])

    # ------------------------------------------------------------------
    def _guide_bar(self, status):
        items = []
        for n, title, icon, _text in STEPS:
            if self.booking_type != "container" and n in RORO_TEXT:
                title = RORO_TEXT[n][0]
            st = status[n]
            mark = Markup('<i class="fa fa-check"/>') if st == "done" else (
                Markup('<i class="fa fa-minus"/>') if st == "skip" else str(n))
            items.append(Markup(
                '<div class="o_ufi_gbar_item o_ufi_g_%s"><span class="o_ufi_gbar_num">%s</span>'
                '<span class="o_ufi_gbar_label">%s</span></div>') % (st, mark, title))
        return Markup('<div class="o_ufi_gbar">%s</div>') % Markup("").join(items)

    def _guide_head(self, n, title, icon, text, detail, money, st):
        num = Markup('<i class="fa fa-check"/>') if st == "done" else str(n)
        return Markup(
            '<div class="o_ufi_ghead o_ufi_g_%(st)s" role="button" tabindex="0" title="Show or hide this step">'
            '<span class="o_ufi_gnum">%(num)s</span>'
            '<div class="o_ufi_gbody">'
            '<div class="o_ufi_gtitle"><i class="fa %(icon)s me-1"/>%(title)s '
            '<span class="o_ufi_gpill">%(label)s</span><i class="fa fa-angle-down o_ufi_gmore"/></div>'
            '<div class="o_ufi_gtext">%(text)s</div>'
            '%(detail)s'
            '<div class="o_ufi_gmoney"><i class="fa fa-money me-1" title="Money"/><b>Money:</b> %(money)s</div>'
            '</div></div>') % {
            "st": st, "num": num, "icon": icon, "title": title, "label": STATUS_LABEL[st], "text": text,
            "detail": Markup('<div class="o_ufi_gdetail">%s</div>') % detail if detail else "",
            "money": money,
        }

    def _fmt(self, amount):
        return Markup("<b>%s</b>") % (f"{self.currency_id.symbol or ''} {amount:,.0f}".strip())

    def _acc(self, account, fallback):
        return Markup("<i>%s</i>") % (account.display_name if account else fallback)

    def _guide_detail(self, n):
        rec = self
        if n == 1:
            if rec.state == "draft":
                missing = [label for field, label in (("carrier_reference", "carrier booking number"),
                                                      ("cutoff", "cut-off"), ("carrier_cost", "shipping line's cost"))
                           if not rec[field]]
                if "carrier booking number" in missing:
                    return escape("Type the carrier booking number below and save: the booking is then confirmed.")
                return "Save to confirm the booking."
            return escape(f"Booked with {rec.carrier_id.name or '-'}, number {rec.carrier_reference or '-'}.")
        if n == 2:
            st = rec.guide_bill_state
            if st == "posted":
                return "The carrier bill is confirmed."
            if st == "draft":
                return "A draft carrier bill exists. Check the amount against the shipping line's invoice, then press Confirm carrier bill."
            if rec.state == "draft":
                return "After booking, press Record carrier bill when the shipping line's invoice arrives."
            return ("When the shipping line's invoice arrives, check its amount below and press Record carrier bill "
                    "(any time before sailing).")
        if n == 3:
            if rec.booking_type != "container":
                return False
            if rec.container_count > 1 and not rec.all_empty_arrived:
                return escape(f"{rec.empty_arrived_count} of {rec.container_count} empty containers are in the yard. "
                              "Each container has its own line: plan its truck, and press Received when it arrives.")
            if rec.container_count > 1:
                return escape(f"All {rec.container_count} empty containers are in the yard.")
            if rec.container_out_date:
                free = (f" Free days left: {rec.free_days_left}." if rec.customer_free_days else "")
                return escape(f"Empty container arrived on {rec.container_out_date:%-d %b %Y}.{free}")
            return "When the empty container is at the yard, press Empty container received in yard. (Optional: it starts the demurrage clock.)"
        if n == 4:
            if rec.booking_type == "container":
                text = (f"{rec.container_count} containers, " if rec.container_count > 1 else "") \
                    + f"{rec.car_count} of {rec.max_cars} places used, {rec.loaded_count} loaded."
                if rec.state in ("open", "vanning") and rec.car_count and rec.loaded_count < rec.car_count:
                    text += " Press Scan cars as each car goes in."
                elif rec.state in ("open", "vanning") and rec.loaded_count:
                    text += (" Type each container and seal number, then press Close all containers."
                             if rec.container_count > 1 else
                             " Type the container and seal numbers, then press Close container.")
                return escape(text)
            return escape(f"{rec.car_count} car(s) on this sailing.")
        if n == 5:
            parts = []
            if rec.state in ("closed", "shipped", "done"):
                parts.append("Export papers done" if rec.export_papers_done else "Export papers not done yet")
                if not rec.export_papers_done:
                    parts[-1] += " (Master B/L received marks them done)"
                bls = rec.bl_ids.filtered(lambda b: b.state != "cancel")
                if rec.bl_issued:
                    parts.append(f"Master B/L {rec.bl_number} received" + (
                        f" (covers {bls[:1].container_count} containers)" if bls[:1].container_count > 1 else ""))
                elif bls:
                    parts.append(f"Master B/L {bls[0].name} is entered: press Master B/L received")
                else:
                    parts.append("Type the master B/L number and press Master B/L received")
                if rec.booking_type == "container" and rec.container_return_date:
                    parts.append(f"Container back at port on {rec.container_return_date:%-d %b %Y}" if rec.container_count < 2
                                 else f"All containers at the port on {rec.container_return_date:%-d %b %Y}")
                elif rec.container_count > 1:
                    boxes = rec.container_ids.filtered("loaded_count")
                    parts.append(f"{len(boxes.filtered('returned_date'))} of {len(boxes)} loaded containers at the port")
            return escape(". ".join(parts) + ".") if parts else False
        if n == 6:
            if rec.state not in ("closed", "shipped", "done"):
                return False
            parts = []
            if rec.to_invoice_amount:
                parts.append(f"{rec.to_invoice_amount:,.0f} waiting to be invoiced: press Invoice customers")
            if rec.id and self.env["account.move"].has_access("read"):
                drafts = rec._ui_moves().filtered(lambda m: m.move_type == "out_invoice" and m.state == "draft")
                if drafts:
                    parts.append(f"{len(drafts)} draft invoice(s): press Invoice customers to confirm them")
            houses = rec.house_bl_ids
            free = houses.filtered(lambda h: h.state == "released")
            if rec.bl_released:
                parts.append("Every customer's B/L is released" + (
                    ": press Close booking when the cars have arrived" if rec.state == "shipped" else ""))
            elif free:
                held = (houses - free).partner_id.mapped("name")
                parts.append(f"{len(free)} of {len(houses)} customer B/Ls released, still held: {', '.join(held)}")
            elif houses:
                parts.append("Each customer's B/L is held until that customer pays")
            else:
                parts.append("The customers' B/Ls are made when the master B/L is received (step 5)")
            return escape(". ".join(parts) + ".")
        return False

    def _guide_money(self, n, bill):
        rec = self
        c = rec.company_id
        wip, cogs, unused = c.ufi_wip_account_id, c.ufi_freight_cost_account_id, c.ufi_unrecovered_account_id
        setup = "" if rec._wip_accounts_ok() and unused else Markup(
            ' <span class="text-danger">The WIP accounts are not set yet: press Set up WIP accounts in step 2 '
            '(one time only).</span>')
        moves = rec.sudo().wip_move_ids
        release = moves.filtered(lambda m: "WIP release" in (m.ref or ""))
        left = moves - release
        if n == 1:
            return Markup("nothing is posted when you book. The expected carrier cost %s is a plan only.") % (
                rec._fmt(rec.carrier_cost))
        if n == 2:
            if bill and bill.state == "posted":
                return Markup("bill %s posted: %s into %s, owed to %s.") % (
                    _a(bill), rec._fmt(bill.amount_untaxed), rec._acc(wip, "WIP"), rec.carrier_id.name)
            if bill:
                return Markup("a draft bill for %s is waiting (%s). Nothing is posted until you Confirm it.") % (
                    rec._fmt(bill.amount_untaxed), _a(bill, "open it"))
            return Markup("nothing yet. The bill will put %s into %s (not cost yet).%s") % (
                rec._fmt(rec.carrier_cost), rec._acc(wip, "WIP"), setup)
        if n == 3:
            if rec.booking_type != "container":
                return "no entry. Terminal charges are billed by the vendor."
            return ("no entry here. When the transport vendor's bill is confirmed, this booking's share of the truck cost "
                    "goes into WIP, then onto the cars like the freight.")
        if n == 4:
            if release:
                amount = sum(release.line_ids.filtered(lambda l: l.account_id == wip).mapped("credit"))
                links = Markup(", ").join(_a(m) for m in release)
                return Markup("%s moved %s from %s to cost of sales %s: %s per loaded car.") % (
                    links, rec._fmt(amount), rec._acc(wip, "WIP"), rec._acc(cogs, "freight cost"),
                    rec._fmt(rec.wip_per_place))
            per = rec.carrier_cost / rec.max_cars if rec.booking_type == "container" and rec.max_cars else 0
            if rec.state in ("closed", "shipped", "done"):
                return Markup("nothing moved yet, because the carrier bill is not confirmed. When you confirm it, "
                              "its cost goes straight from %s to cost of sales %s for the loaded cars.%s") % (
                    rec._acc(wip, "WIP"), rec._acc(cogs, "freight cost"), setup)
            if rec.booking_type != "container":
                return Markup("when you press Cars at terminal, the shipping line cost moves from %s into cost of sales %s, "
                              "shared over the cars handed in, and the lines to invoice are created.%s") % (
                    rec._acc(wip, "WIP"), rec._acc(cogs, "freight cost"), setup)
            return Markup("when you close the container, each loaded car takes its share%s from %s into "
                          "cost of sales %s, and the lines to invoice are created.%s") % (
                Markup(" (about %s)") % rec._fmt(per) if per else "", rec._acc(wip, "WIP"),
                rec._acc(cogs, "freight cost"), setup)
        if n == 5:
            if left:
                amount = abs(sum(left.line_ids.filtered(lambda l: l.account_id == wip).mapped("balance")))
                links = Markup(", ").join(_a(m) for m in left)
                return Markup("%s moved the cost of unused space %s from %s to %s.") % (
                    links, rec._fmt(amount), rec._acc(wip, "WIP"), rec._acc(unused, "unused space"))
            if rec.booking_type != "container":
                return Markup("no unused space on RoRo: the whole cost was shared over the cars handed in.")
            if rec.state in ("shipped", "done"):
                return Markup("no unused space. Nothing was left in WIP at sailing.")
            return Markup("when you press Sailed, anything left in WIP (free places) moves to %s.") % (
                rec._acc(unused, "unused space"))
        if n == 6:
            invoices = rec._ui_moves().filtered(lambda m: m.move_type == "out_invoice") if rec.id else []
            if invoices:
                links = Markup(", ").join(_a(m) for m in invoices)
                text = Markup("invoices %s. Revenue %s, cost %s, gross profit %s.") % (
                    links, rec._fmt(rec.revenue), rec._fmt(rec.cost), rec._fmt(rec.profit))
                if invoices.filtered(lambda m: m.state == "draft"):
                    text += Markup(" Draft invoices count once confirmed.")
                return text
            return Markup("Invoice customers makes one confirmed invoice per customer: the customer owes you, and the "
                          "freight is booked as revenue. Profit = revenue minus the cost from steps 4 and 5.")
        return ""

    # ------------------------------------------------------------------
    # one-button steps for the drayage legs
    # ------------------------------------------------------------------
    def _guide_leg(self, leg_type):
        self.ensure_one()
        if self.booking_type != "container":
            raise UserError("RoRo has no container.")
        if leg_type == "1_empty":
            boxes = self.container_ids.filtered(lambda c: not c.empty_in_date)
        else:
            boxes = (self.container_ids.filtered("loaded_count") or self.container_ids).filtered(
                lambda c: not c.returned_date)
        boxes._record_move(leg_type)
        return True

    def action_guide_setup_accounts(self):
        if not (self.env.user.has_group("ufi_shipping.group_ufi_accounts")
                or self.env.user.has_group("ufi_shipping.group_ufi_admin")):
            raise UserError("Ask the accounts team to set up the WIP accounts.")
        created = self.company_id.sudo()._ufi_setup_wip_accounts()
        if created:
            self.message_post(body="WIP accounts set up: " + ", ".join(created) + ".")
        return True

    def action_guide_confirm_carrier_bill(self):
        """Confirm the draft carrier bill from the booking, without opening it."""
        for rec in self:
            bill = rec._guide_bill()
            if not bill or bill.state != "draft":
                raise UserError("There is no draft carrier bill to confirm.")
            bill = bill.with_env(self.env)
            if not bill.invoice_date:
                bill.invoice_date = fields.Date.context_today(rec)
            bill.action_post()
        return True

    def action_guide_confirm_invoices(self):
        """Confirm every draft customer invoice of this booking in one go."""
        for rec in self:
            drafts = rec._ui_moves().filtered(lambda m: m.move_type == "out_invoice" and m.state == "draft")
            if not drafts:
                raise UserError("There is no draft invoice to confirm.")
            for inv in drafts:
                if not inv.invoice_date:
                    inv.invoice_date = fields.Date.context_today(rec)
            drafts.action_post()
        return True

    def action_done(self):
        """Close the booking only when its money is complete, so profit is right."""
        for rec in self:
            problems = []
            bill = rec._guide_bill()
            if rec.booking_type == "container" and (not bill or bill.state != "posted"):
                problems.append("the carrier bill is not confirmed (step 2)")
            waiting = rec._ui_waiting_charges() if rec.id else []
            if waiting:
                problems.append("some lines are not invoiced yet: " + ", ".join(
                    sorted(set(waiting.mapped(lambda c: c.name or c.service_type)))) + " (press Invoice customers)")
            if rec.id and rec.sudo()._ui_moves().filtered(lambda m: m.move_type == "out_invoice" and m.state == "draft"):
                problems.append("some customer invoices are still drafts (press Invoice customers)")
            if problems:
                raise UserError(f"{rec.name} cannot be closed yet: " + "; ".join(problems) + ".")
        return super().action_done()

    def action_guide_empty_arrived(self):
        return self._guide_leg("1_empty")

    def action_guide_container_returned(self):
        return self._guide_leg("2_loaded")


class AccountMoveGuide(models.Model):
    """A carrier bill confirmed after the container closed: release its WIP at once, so nothing is left behind."""
    _inherit = "account.move"

    def _post(self, soft=True):
        posted = super()._post(soft=soft)
        bookings = posted.filtered(lambda m: m.move_type in ("in_invoice", "in_refund")).line_ids.ufi_booking_id
        late = bookings.filtered(lambda b: b.state in ("closed", "shipped", "done") and b._wip_accounts_ok())
        for booking in late.sudo():
            booking.invalidate_recordset(["wip_balance"])
            if booking.currency_id.is_zero(booking.wip_balance):
                continue
            booking._release_wip(moves=posted)
            if booking.state in ("shipped", "done"):
                booking._book_unused_space()
        return posted


class UfiBookingFewerSteps(models.Model):
    """Fewer clicks: each guide step has one main button that does the whole step."""
    _inherit = "ufi.booking"

    # 1. a booking with a carrier booking number is booked: no separate Confirm press
    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        # sample data keeps the stages it was made with
        if not self.env.context.get("ufi_no_auto_confirm"):
            records._ufi_auto_confirm()
        return records

    def write(self, vals):
        res = super().write(vals)
        if ("carrier_reference" in vals or "carrier_id" in vals) and not self.env.context.get("ufi_no_auto_confirm"):
            self._ufi_auto_confirm()
        return res

    def _ufi_auto_confirm(self):
        ready = self.filtered(lambda b: b.state == "draft" and b.carrier_reference and b.carrier_id and b.pod_id)
        if ready:
            ready.with_context(tracking_disable=False).write({"state": "open"})

    # 2. one press: the carrier bill is made, confirmed and its cost goes into WIP
    def action_guide_record_carrier_bill(self):
        self.ensure_one()
        if self.guide_setup_missing:
            self.action_guide_setup_accounts()
        self.with_context(ufi_record_bill=True).action_create_carrier_bill()
        self.invalidate_recordset(["move_line_ids"])
        bill = self._guide_bill()
        if bill and bill.state == "draft":
            self.action_guide_confirm_carrier_bill()
        return True

    # 5. one press: export papers done + B/L made for this booking's containers + issued
    def action_guide_issue_bl(self):
        for rec in self:
            if not rec.export_papers_done:
                rec.action_export_done()
            if not rec.bl_ids.filtered(lambda b: b.state in ("draft", "issued", "released")) and not rec.bl_number:
                raise UserError("Type the master B/L number from the shipping line first.")
            rec.action_issue_bl()
        return True

    def action_sail(self):
        # the loaded container is at the port when the ship sails: record leg 2 if nobody did
        for rec in self.filtered(lambda b: b.booking_type == "container" and not b.container_return_date
                                 and b.state == "closed"):
            rec._guide_leg("2_loaded")
        return super().action_sail()

    # 6. one press: invoice every waiting line and confirm the invoices
    def action_guide_invoice_confirm(self):
        self.ensure_one()
        if self._ui_waiting_charges():
            self.action_ui_invoice()
        if self.sudo()._ui_moves().filtered(lambda m: m.move_type == "out_invoice" and m.state == "draft"):
            self.action_guide_confirm_invoices()
        return True
