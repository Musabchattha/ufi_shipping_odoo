"""Process boards: the Drayage trip board and the Parking 'Yard today' page.

Both are opened fresh every time (a temporary record), so they always show the live state.
"""
import re
from datetime import datetime, time, timedelta

from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError

OPEN_TRIP = ("draft", "planned", "picked_up", "on_way", "delivered")


def _day(value):
    return value.strftime("%d %b") if value else "-"


class UfiDrayageBoard(models.TransientModel):
    """2. Drayage: every container that needs a truck, and a suggested combined trip."""
    _name = "ufi.drayage.board"
    _description = "Drayage trip board"

    date = fields.Date("Trip date", default=fields.Date.context_today, required=True)
    pair_loaded_id = fields.Many2one("ufi.booking.container", "Deliver loaded",
                                     domain="[('id', 'in', loaded_ids)]")
    pair_empty_id = fields.Many2one("ufi.booking.container", "Then collect empty",
                                    domain="[('id', 'in', empty_ids)]")
    pair_html = fields.Html(compute="_compute_pair_html", sanitize=False)
    empty_ids = fields.Many2many("ufi.booking.container", compute="_compute_lists", string="Empties to collect")
    loaded_ids = fields.Many2many("ufi.booking.container", compute="_compute_lists",
                                  string="Loaded containers to deliver")
    trip_ids = fields.Many2many("ufi.trip", compute="_compute_lists", string="Trips")
    warning_html = fields.Html(compute="_compute_lists", sanitize=False)
    pair_days = fields.Integer(compute="_compute_lists")

    def _compute_display_name(self):
        for rec in self:
            rec.display_name = "Trip board"

    @api.model
    def action_open(self):
        board = self.create({})
        board._suggest()
        return {"type": "ir.actions.act_window", "name": "Trip board", "res_model": self._name,
                "res_id": board.id, "view_mode": "form", "views": [[False, "form"]], "target": "current",
                "context": {"form_view_initial_mode": "edit"}}

    # ------------------------------------------------------------------
    @api.model
    def _needs_empty(self):
        boxes = self.env["ufi.booking.container"].search([
            ("process_stage", "=", "pickup"), ("booking_id.booking_type", "=", "container")])
        return boxes.filtered(lambda c: not c._truck_legs("1_empty")).sorted(
            lambda c: (c.cutoff or datetime.max, c.booking_id.id, c.sequence))

    @api.model
    def _needs_delivery(self):
        boxes = self.env["ufi.booking.container"].search([("process_stage", "=", "sealed")])
        return boxes.filtered(lambda c: not c._truck_legs("2_loaded")).sorted(
            lambda c: (c.cutoff or datetime.max, c.id))

    @api.model
    def _matches(self, loaded, empty, on_date):
        """The matching rule (to confirm with operations):
        1. the loaded container is Vanning Complete; 2. it goes to the port where the empty is collected;
        3. the trip date is between its CY Open Date and its Cut-Off Date; 4. its cut-off is within the days set."""
        lb, eb = loaded.booking_id, empty.booking_id
        if lb == eb and loaded == empty:
            return False
        if not lb.pol_id or lb.pol_id != eb.pol_id:
            return False
        if lb.depot and eb.depot and lb.depot.strip().lower() != eb.depot.strip().lower():
            return False
        if not lb.cutoff or on_date > lb.cutoff.date():
            return False
        if lb.cy_open_date and on_date < lb.cy_open_date.date():
            return False
        days = lb.company_id.ufi_pair_days or 7
        return (lb.cutoff.date() - on_date).days <= days and empty not in loaded.drayage_ignored_ids

    def _pairs(self):
        self.ensure_one()
        empties = self._needs_empty()
        pairs = []
        for loaded in self._needs_delivery():
            for empty in empties:
                if self._matches(loaded, empty, self.date):
                    pairs.append((loaded, empty))
                    break
        return pairs

    def _suggest(self):
        for rec in self:
            pairs = rec._pairs()
            rec.pair_loaded_id, rec.pair_empty_id = (pairs[0] if pairs else (False, False))

    @api.onchange("date")
    def _onchange_date(self):
        self._suggest()

    @api.depends("date")
    def _compute_lists(self):
        Trip = self.env["ufi.trip"]
        for rec in self:
            rec.empty_ids = self._needs_empty()
            rec.loaded_ids = self._needs_delivery()
            rec.pair_days = self.env.company.ufi_pair_days or 7
            today_start = datetime.combine(rec.date or fields.Date.today(), time.min)
            rec.trip_ids = Trip.search([
                ("trip_type", "=", "drayage"), "|", ("state", "in", OPEN_TRIP),
                "&", ("state", "=", "done"), ("date_start", ">=", today_start)], order="date_start, id")
            warnings = []
            for box in rec.loaded_ids.filtered("cutoff_warning"):
                warnings.append(Markup("<li><b>%s</b> (%s) is sealed, cut-off %s, and has no trip yet.</li>") % (
                    box.name, box.booking_id.display_name, _day(box.cutoff)))
            for trip in rec.trip_ids.filtered(lambda t: t.state in OPEN_TRIP):
                for leg in trip.leg_ids.filtered(lambda l: l.leg_type == "2_loaded" and l.state != "done"):
                    if leg.cutoff and trip.date_start > leg.cutoff:
                        warnings.append(Markup("<li><b>%s</b> is planned after the cut-off of %s (%s). "
                                               "Move the trip or the booking dates.</li>") % (
                            trip.name, leg.booking_id.display_name, _day(leg.cutoff)))
            rec.warning_html = Markup("<ul class='mb-0'>%s</ul>") % Markup("").join(warnings) if warnings else False

    @api.depends("pair_loaded_id", "pair_empty_id")
    def _compute_pair_html(self):
        for rec in self:
            loaded, empty = rec.pair_loaded_id, rec.pair_empty_id
            if not (loaded and empty):
                rec.pair_html = False
                continue
            port = loaded.booking_id.depot or loaded.booking_id.pol_id.name or "-"
            rec.pair_html = Markup(
                "<div class='row g-3'>"
                "<div class='col-md-4'><div class='text-muted'>Deliver loaded</div><div class='fs-5 fw-bold'>%s</div>"
                "<div class='text-muted'>%s, cut-off %s</div></div>"
                "<div class='col-md-4'><div class='text-muted'>Then collect empty</div><div class='fs-5 fw-bold'>%s</div>"
                "<div class='text-muted'>%s, %s</div></div>"
                "<div class='col-md-4'><div class='text-muted'>Port address</div><div class='fs-5 fw-bold'>%s</div>"
                "<div class='text-muted'>same for both</div></div></div>") % (
                loaded.name, loaded.booking_id.display_name, _day(loaded.cutoff),
                f"{dict(empty._fields['container_size'].selection).get(empty.container_size, '')}, "
                f"line {list(empty.booking_id.container_ids).index(empty) + 1}",
                empty.booking_id.display_name, empty.booking_id.destination_country_id.name or empty.booking_id.pod_id.name,
                port)

    # ------------------------------------------------------------------
    def _trip_start(self):
        self.ensure_one()
        if self.date == fields.Date.context_today(self):
            return fields.Datetime.now()
        return datetime.combine(self.date, time(8, 0))

    def action_plan_pair(self):
        """One truck: the loaded container to the port, then an empty one back to the yard."""
        self.ensure_one()
        loaded, empty = self.pair_loaded_id, self.pair_empty_id
        if not (loaded and empty):
            raise UserError("Choose the loaded container and the empty container first.")
        if not loaded._ready_for_port():
            raise UserError(f"{loaded.name} is not sealed yet.")
        loaded._drop_draft_legs("2_loaded")
        empty._drop_draft_legs("1_empty")
        Charge = self.env["ufi.charge"]
        start = self._trip_start()
        trip = self.env["ufi.trip"].create({
            "trip_type": "drayage", "drayage_pattern": "combined",
            "booking_id": loaded.booking_id.id, "empty_booking_id": empty.booking_id.id,
            "date_start": start, "date_end": start + timedelta(hours=4),
            "customer_charge": Charge._usual_price("drayage"),
            "empty_customer_charge": Charge._usual_price("drayage"),
            "leg_ids": [(0, 0, dict(loaded.booking_id._drayage_leg_vals("2_loaded", loaded), sequence=10)),
                        (0, 0, dict(empty.booking_id._drayage_leg_vals("1_empty", empty), sequence=20))],
        })
        return loaded._open_trip(trip)

    def action_ignore_pair(self):
        self.ensure_one()
        if self.pair_loaded_id and self.pair_empty_id:
            self.pair_loaded_id.drayage_ignored_ids = [(4, self.pair_empty_id.id)]
        self._suggest()
        return {"type": "ir.actions.act_window", "res_model": self._name, "res_id": self.id, "view_mode": "form",
                "views": [[False, "form"]], "target": "current", "name": "Trip board"}

    def action_refresh(self):
        return self.action_open()


class UfiYardBoard(models.TransientModel):
    """3. Parking: cars and containers in the yard, in separate lists, and the positions in use."""
    _name = "ufi.yard.board"
    _description = "Yard today"

    stay_ids = fields.Many2many("ufi.yard.stay", compute="_compute_lists", string="Cars")
    container_ids = fields.Many2many("ufi.booking.container", compute="_compute_lists", string="Containers")
    positions_html = fields.Html(compute="_compute_lists", sanitize=False)
    no_position_count = fields.Integer(compute="_compute_lists")
    expected_count = fields.Integer(compute="_compute_lists")

    def _compute_display_name(self):
        for rec in self:
            rec.display_name = "Yard today"

    @api.model
    def action_open(self):
        board = self.create({})
        return {"type": "ir.actions.act_window", "name": "Yard today", "res_model": self._name,
                "res_id": board.id, "view_mode": "form", "views": [[False, "form"]], "target": "current"}

    @api.model
    def _containers_in_yard(self):
        return self.env["ufi.booking.container"].search([
            ("empty_in_date", "!=", False), ("returned_date", "=", False),
            ("booking_id.state", "not in", ("cancel", "done", "shipped"))], order="yard_position, id")

    @staticmethod
    def _area(position):
        position = (position or "").strip().upper()
        if not position:
            return ""
        match = re.match(r"^([A-Z]+)", position)
        return match.group(1) if match else position.split("-")[0]

    def _compute_lists(self):
        Stay = self.env["ufi.yard.stay"]
        for rec in self:
            stays = Stay.search([("state", "=", "in")], order="slot, checkin_date")
            boxes = self._containers_in_yard()
            rec.stay_ids, rec.container_ids = stays, boxes
            rec.no_position_count = len(boxes.filtered(lambda c: not c.yard_position))
            rec.expected_count = Stay.search_count([("state", "=", "expected")])
            used = {}
            for slot in stays.mapped("slot") + boxes.mapped("yard_position"):
                area = self._area(slot)
                if area:
                    used[area] = used.get(area, 0) + 1
            zones = {z.name.strip().upper(): z.capacity for z in self.env["ufi.yard.zone"].search([])}
            for area in zones:
                used.setdefault(area, 0)
            rows = []
            for area in sorted(used):
                cap = zones.get(area)
                free = str(max(cap - used[area], 0)) if cap else "-"
                rows.append(Markup("<tr><td>%s</td><td class='text-end'>%s</td><td class='text-end'>%s</td></tr>")
                            % (area, used[area], free))
            unplaced = len(stays.filtered(lambda s: not s.slot)) + rec.no_position_count
            if unplaced:
                rows.append(Markup("<tr class='text-muted'><td>No position yet</td><td class='text-end'>%s</td>"
                                   "<td></td></tr>") % unplaced)
            rec.positions_html = Markup(
                "<table class='table table-sm o_ufi_proc_table mb-0'><thead><tr><th>Area</th>"
                "<th class='text-end'>Used</th><th class='text-end'>Free</th></tr></thead><tbody>%s</tbody></table>"
            ) % Markup("").join(rows) if rows else Markup("<p class='text-muted mb-0'>The yard is empty.</p>")

    def action_car_arrival(self):
        return self.env["ir.actions.act_window"]._for_xml_id("ufi_shipping.action_ufi_yard_checkin")

    def action_expected(self):
        return self.env["ir.actions.act_window"]._for_xml_id("ufi_shipping.action_ufi_yard_expected")

    def action_refresh(self):
        return self.action_open()
