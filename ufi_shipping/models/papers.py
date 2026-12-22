"""What travels with the cars: the shipping line's booking paper, the loading list of each container, the extra
declaration for hybrid and electric cars, and the terminal's gate receipts (EIR)."""
from urllib.parse import quote

from odoo import api, fields, models
from odoo.exceptions import UserError

from .car_names import container_number_problem, guess_fuel

FUEL = [("normal", "Petrol or diesel"), ("hybrid", "Hybrid"), ("electric", "Electric")]
SPECIAL = ("hybrid", "electric")


class UfiVehiclePapers(models.Model):
    _inherit = "ufi.vehicle"

    consignee_id = fields.Many2one("res.partner", "Consignee", tracking=True,
                                   help="Who receives this car at destination, when it is not the customer. Cars with "
                                        "another consignee get their own B/L.")
    fuel_type = fields.Selection(FUEL, "Engine", default="normal", required=True, tracking=True,
                                 help="Shipping lines ask for an extra declaration for hybrid and electric cars.")
    inspection_needed = fields.Boolean("Inspection needed", default=True, tracking=True,
                                       help="Off for destinations that do not ask for an inspection.")

    @api.onchange("chassis_number", "model_id")
    def _onchange_fuel(self):
        guess = guess_fuel(self.chassis_number, self.model_id.name)
        if guess != "normal":
            self.fuel_type = guess

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if "fuel_type" not in vals:
                vals["fuel_type"] = guess_fuel(vals.get("chassis_number"))
        cars = super().create(vals_list)
        cars._ufi_declaration_again()
        return cars

    def write(self, vals):
        before = {car: (car.booking_id, car.fuel_type in SPECIAL) for car in self} \
            if vals.keys() & {"booking_id", "fuel_type"} else {}
        res = super().write(vals)
        self.filtered(lambda c: c in before
                      and before[c] != (c.booking_id, c.fuel_type in SPECIAL))._ufi_declaration_again()
        return res

    def _ufi_declaration_again(self):
        """A hybrid added after the declaration was sent is not on it: ask again."""
        self.filtered(lambda c: c.fuel_type in SPECIAL).booking_id.sudo().filtered(
            "hybrid_papers_sent").hybrid_papers_sent = False


class UfiBookingPapers(models.Model):
    _inherit = "ufi.booking"

    carrier_confirmation = fields.Binary("Booking confirmation (PDF)", attachment=True, copy=False)
    carrier_confirmation_name = fields.Char(copy=False)
    hybrid_count = fields.Integer(compute="_compute_hybrid")
    hybrid_cars = fields.Char(compute="_compute_hybrid")
    hybrid_papers_sent = fields.Boolean("Hybrid declaration sent", tracking=True, copy=False)
    hybrid_declaration = fields.Binary("Hybrid declaration", attachment=True, copy=False)
    hybrid_declaration_name = fields.Char(copy=False)
    loading_text = fields.Text("Loading list", compute="_compute_loading_text")
    container_number_problem = fields.Char(compute="_compute_container_number_problem")

    @api.depends("vehicle_ids.fuel_type", "vehicle_ids.chassis_number")
    def _compute_hybrid(self):
        for rec in self:
            cars = rec.vehicle_ids.filtered(lambda c: c.fuel_type in SPECIAL)
            rec.hybrid_count = len(cars)
            rec.hybrid_cars = ", ".join(f"{c.model_id.name or 'Car'} {c.chassis_number}" for c in cars)

    @api.depends("container_ids.container_number")
    def _compute_container_number_problem(self):
        for rec in self:
            bad = [f"{box.container_number}: {problem}" for box in rec.container_ids
                   if (problem := container_number_problem(box.container_number))]
            rec.container_number_problem = " ".join(bad) or False

    @api.depends("container_ids.vehicle_ids.loaded", "container_ids.container_number", "container_ids.seal_number")
    def _compute_loading_text(self):
        for rec in self:
            boxes = rec.container_ids.filtered("loaded_count")
            rec.loading_text = "\n\n".join(
                box._loading_text(n if len(boxes) > 1 else 0) for n, box in enumerate(boxes, 1)) or False

    def action_hybrid_papers_sent(self):
        self.write({"hybrid_papers_sent": True})

    def action_loading_list(self):
        self.ensure_one()
        if not self.loading_text:
            raise UserError("No car is loaded yet. Scan the cars, or paste the yard's loading list.")
        view = self.env.ref("ufi_shipping.ufi_booking_loading_form")
        return {"type": "ir.actions.act_window", "name": f"Loading list {self.name}", "res_model": "ufi.booking",
                "res_id": self.id, "view_mode": "form", "views": [[view.id, "form"]], "target": "new"}

    def action_print_loading_list(self):
        return self.env.ref("ufi_shipping.action_report_loading_list").report_action(self)

    def action_whatsapp_loading_list(self):
        """Opens WhatsApp with the text filled in; the person chooses the group and presses send."""
        self.ensure_one()
        return {"type": "ir.actions.act_url", "url": "https://wa.me/?text=" + quote(self.loading_text or ""),
                "target": "new"}

    def action_paste_loading_list(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "name": f"Paste a loading list: {self.name}",
                "res_model": "ufi.car.paste", "view_mode": "form", "views": [[False, "form"]], "target": "new",
                "context": {"default_booking_id": self.id}}


class UfiContainerPapers(models.Model):
    _inherit = "ufi.booking.container"

    gross_weight = fields.Float("Gross weight (kg)", compute="_compute_gate", digits=(10, 0))
    terminal_slot = fields.Char("Place at the terminal", compute="_compute_gate")

    @api.depends("leg_ids.weight_kg", "leg_ids.terminal_slot", "leg_ids.leg_type")
    def _compute_gate(self):
        for rec in self:
            leg = rec.sudo().leg_ids.filtered(lambda l: l.leg_type == "2_loaded" and (l.weight_kg or l.terminal_slot))[-1:]
            rec.gross_weight = leg.weight_kg
            rec.terminal_slot = leg.terminal_slot

    def _loaded_cars(self):
        self.ensure_one()
        return self.vehicle_ids.filtered("loaded").sorted(lambda c: (c.loading_sequence, c.id))

    def _loading_text(self, number=0):
        """The message the yard sends for one container."""
        self.ensure_one()
        cars = self._loaded_cars()
        lines = [f"Container Number {number}"] if number else []
        lines.append(f"Container Number: {self.container_number or 'not known yet'}")
        if self.seal_number:
            lines.append(f"Seal Number: {self.seal_number}")
        lines.append(f"Total Vehicle Loaded {len(cars)}")
        lines += [f"{car.model_id.name or 'Car'} Chassis: {car.chassis_number}"
                  + (f" ({dict(FUEL)[car.fuel_type]})" if car.fuel_type in SPECIAL else "") for car in cars]
        return "\n".join(lines)


class UfiTripLegReceipt(models.Model):
    """The terminal's gate receipt (EIR): gate out for the empty, gate in for the loaded container."""
    _inherit = "ufi.trip.leg"

    gate_time = fields.Datetime("Gate time")
    gate_place = fields.Char("Terminal")
    weight_kg = fields.Float("Weight on the receipt (kg)", digits=(10, 0))
    terminal_slot = fields.Char("Place at the terminal")
    seal_number = fields.Char("Seal number")
    receipt = fields.Binary("Photo of the receipt", attachment=True)
    receipt_name = fields.Char()
    has_receipt = fields.Boolean("Receipt", compute="_compute_has_receipt", store=True)
    receipt_problem = fields.Char(compute="_compute_receipt_problem")

    @api.depends("gate_time", "weight_kg", "receipt_name")
    def _compute_has_receipt(self):
        for rec in self:
            rec.has_receipt = bool(rec.gate_time or rec.weight_kg or rec.receipt_name)

    @api.depends("container_number", "seal_number", "container_id")
    def _compute_receipt_problem(self):
        for rec in self:
            box = rec.sudo().container_id
            plain = lambda n: (n or "").replace(" ", "").replace("-", "").upper()
            problem = container_number_problem(rec.container_number)
            if box.container_number and rec.container_number and plain(box.container_number) != plain(rec.container_number):
                problem = f"The booking says {box.container_number}. Check which container this is."
            elif rec.leg_type == "2_loaded" and box.seal_number and rec.seal_number \
                    and plain(box.seal_number) != plain(rec.seal_number):
                problem = f"The booking says seal {box.seal_number}."
            rec.receipt_problem = problem

    def write(self, vals):
        res = super().write(vals)
        if vals.keys() & {"gate_time", "seal_number", "container_number"}:
            self._receipt_to_container()
        return res

    def _receipt_to_container(self):
        """Fill what the container does not know yet. The gate date counts for the free days."""
        for leg in self.filtered("container_id"):
            box, vals = leg.sudo().container_id, {}
            if leg.container_number and not box.container_number:
                vals["container_number"] = leg.container_number
            if leg.seal_number and not box.seal_number:
                vals["seal_number"] = leg.seal_number
            field = "empty_in_date" if leg.leg_type == "1_empty" else "returned_date"
            if leg.gate_time and leg.state == "done":
                day = fields.Datetime.context_timestamp(leg, leg.gate_time).date()
                if box[field] != day:
                    vals[field] = day
            if vals:
                box.write(vals)

    def action_done(self):
        res = super().action_done()
        for leg in self.filtered("gate_time"):
            leg.date = leg.gate_time
        self._receipt_to_container()
        return res

    def action_open_receipt(self):
        self.ensure_one()
        if not self.container_number and self.container_id.container_number:
            self.container_number = self.container_id.container_number
        return {"type": "ir.actions.act_window", "name": "Port receipt", "res_model": "ufi.trip.leg",
                "res_id": self.id, "view_mode": "form", "target": "new",
                "views": [[self.env.ref("ufi_shipping.ufi_trip_leg_receipt_form").id, "form"]]}

    def action_receipt_done(self):
        """Save the receipt and record the move in one press."""
        self.filtered(lambda l: l.state != "done").action_done()
        return {"type": "ir.actions.act_window_close"}
