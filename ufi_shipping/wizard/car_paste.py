"""Paste a list of cars, as it comes from a customer (Excel) or from the yard (WhatsApp)."""
import re
from datetime import datetime, time, timedelta

from odoo import api, fields, models
from odoo.exceptions import UserError

from ..models.car_names import CHASSIS, clean, container_number, guess_fuel, key, known_model
from ..models.papers import FUEL

# column of the pasted table -> words in its heading, most specific first
COLUMNS = [
    ("chassis", ("chassis", "vin", "車台")), ("consignee", ("consignee",)), ("arrival", ("arrival", "入庫")),
    ("destination", ("destination", "country", "port", "仕向")), ("inspection", ("inspection", "検査")),
    ("papers", ("masshou", "massho", "export cert", "抹消")), ("company", ("company", "customer", "owner")),
    ("location", ("location", "place")), ("year", ("year", "年式")), ("container", ("container",)),
    ("name", ("car", "model", "vehicle", "車名")),
]
NO = ("", "no", "n", "not", "none", "-", "x", "×", "未")


class UfiCarPaste(models.TransientModel):
    _name = "ufi.car.paste"
    _description = "Paste a list of cars"

    step = fields.Selection([("paste", "1. Paste"), ("check", "2. Check and save")], default="paste", required=True)
    text = fields.Text("The list")
    booking_id = fields.Many2one("ufi.booking", readonly=True)
    partner_id = fields.Many2one("res.partner", "Customer",
                                 help="For cars whose company is not in the list or not known yet.")
    port_id = fields.Many2one("ufi.port", "Destination port", help="For cars with no port of their own.")
    yard_id = fields.Many2one("ufi.yard", "Yard", default=lambda self: self.env["ufi.yard"].search([], limit=1))
    freight_price = fields.Monetary("Freight price per car", currency_field="currency_id",
                                    help="Only for customers who are not on the booking yet.")
    currency_id = fields.Many2one("res.currency", default=lambda self: self.env.company.currency_id)
    line_ids = fields.One2many("ufi.car.paste.line", "wizard_id", "Cars")
    new_customer_names = fields.Char(compute="_compute_summary")
    summary = fields.Char(compute="_compute_summary")
    problem_count = fields.Integer(compute="_compute_summary")
    warning = fields.Text(readonly=True)

    @api.depends("line_ids.status", "line_ids.skip", "line_ids.partner_id", "partner_id", "booking_id")
    def _compute_summary(self):
        for rec in self:
            lines = rec.line_ids.filtered(lambda l: not l.skip)
            count = lambda s: len(lines.filtered(lambda l: l.status == s))
            rec.problem_count = count("problem")
            rec.summary = f"{len(lines)} car(s): {count('new')} new, {count('known')} already in the app" + (
                f", {rec.problem_count} to complete" if rec.problem_count else "")
            owners = self.env["res.partner"].union(*(l._owner() for l in lines))
            missing = owners - rec.booking_id.customer_line_ids.partner_id if rec.booking_id else owners[:0]
            rec.new_customer_names = ", ".join(missing.mapped("name"))

    def _reopen(self):
        return {"type": "ir.actions.act_window", "res_model": self._name, "res_id": self.id, "view_mode": "form",
                "views": [[False, "form"]], "target": "new", "context": {"dialog_size": "extra-large"},
                "name": f"Paste a loading list: {self.booking_id.name}" if self.booking_id else "Paste a list of cars"}

    # ------------------------------------------------------------------
    # 1. Read
    # ------------------------------------------------------------------
    def action_read(self):
        self.ensure_one()
        rows, warnings = self._parse(self.text or "")
        if not rows:
            raise UserError("No chassis number was found in this text. Copy the rows from Excel with the heading, "
                            "or the message from WhatsApp, for example:\n"
                            "Container Number: UFIU1234560\nHarrier Chassis: ACU30-0123222")
        self.line_ids.unlink()
        seen, vals_list = set(), []
        for row in rows:
            chassis = row["chassis"]
            if chassis in seen:
                warnings.append(f"{chassis} is in the list twice; it is taken once.")
                continue
            seen.add(chassis)
            vals_list.append(self._line_vals(row))
        self.write({"step": "check", "warning": "\n".join(warnings) or False,
                    "line_ids": [(0, 0, vals) for vals in vals_list]})
        return self._reopen()

    def action_back(self):
        self.step = "paste"
        return self._reopen()

    @api.model
    def _parse(self, text):
        """[{chassis, name, container, seal, year, ...}], [warnings]"""
        rows, warnings, columns = [], [], None
        box = {"container": False, "seal": False, "said": 0, "cars": 0}

        def finish_box():
            if box["said"] and box["said"] != box["cars"]:
                warnings.append(f"{box['container'] or 'The list'} says {box['said']} cars, but "
                                f"{box['cars']} chassis numbers were found.")

        for raw in text.splitlines():
            if not raw.strip():
                continue
            sep = "\t" if "\t" in raw else (";" if raw.count(";") > 1 else ("," if raw.count(",") > 1 else None))
            cells = [clean(c) for c in raw.split(sep)] if sep else [clean(raw)]
            line = clean(raw)
            if sep and not CHASSIS.search(line.upper()) and any("chassis" in c.lower() for c in cells):
                columns = {}
                for i, cell in enumerate(cells):
                    for name, words in COLUMNS:
                        if name not in columns and any(w in cell.lower() for w in words):
                            columns[name] = i
                            break
                continue
            row = {}
            if columns and sep and len(cells) > 1:
                row = {name: cells[i] for name, i in columns.items() if i < len(cells) and cells[i]}
                found = CHASSIS.search((row.get("chassis") or "").upper())
                row["chassis"] = found.group(1) if found else (row.get("chassis") or "").upper().replace(" ", "")
                if not re.search(r"\d", row["chassis"]):
                    continue
            else:
                number = container_number(line)
                new_box = re.match(r"(?i)^container\b", line)
                if number or (new_box and re.fullmatch(r"(?i)container\s*(number|no\.?)?\s*[:#]?\s*\d{1,2}", line)):
                    if box["cars"] or (number and box["container"]):
                        finish_box()
                        box = {"container": False, "seal": False, "said": 0, "cars": 0}
                    box["container"] = number or box["container"]
                seal = re.search(r"(?i)\bseal\b[^:]*[:\s]\s*([A-Z0-9-]*\d[A-Z0-9-]*)", line)
                if seal:
                    box["seal"] = seal.group(1).upper()
                said = re.search(r"(?i)\b(?:total|loaded)\b\D*(\d{1,2})\s*$", line)
                if said:
                    box["said"] = int(said.group(1))
                found = CHASSIS.search(line.upper())
                if not found or (seal and not re.search(r"(?i)chassis", line)):
                    continue
                name = re.sub(r"(?i)\b(chassis|number|no)\b\.?", " ", line[:found.start()])
                name = re.sub(r"^\s*\(?\d{1,3}[.)\s]+", "", name)
                row = {"chassis": found.group(1), "name": clean(re.sub(r"[:#\-\t|]+\s*$", "", name.strip(" :#-|")))}
                box["cars"] += 1
            row["container"] = container_number(row.get("container") or "") or box["container"]
            row["seal"] = box["seal"]
            rows.append(row)
        finish_box()
        return rows, warnings

    @api.model
    def _parse_date(self, text):
        """15-12 is 15 December (day first), as in the customers' lists."""
        text, today = clean(text), fields.Date.context_today(self)
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y"):
            try:
                return datetime.strptime(text, fmt).date()
            except ValueError:
                continue
        for fmt in ("%d-%b", "%d %b", "%b %d", "%b-%d", "%d-%B", "%d %B", "%B %d"):  # 10-Dec, as Excel shows it
            try:
                date = datetime.strptime(f"{text} 2000", f"{fmt} %Y").date().replace(year=today.year)
            except ValueError:
                continue
            return date.replace(year=date.year - 1) if date > today + timedelta(days=90) else date
        found = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})", text)
        if not found:
            return False
        day, month = int(found.group(1)), int(found.group(2))
        if month > 12:
            day, month = month, day
        try:
            date = today.replace(month=month, day=day)
        except ValueError:
            return False
        return date.replace(year=date.year - 1) if date > today + timedelta(days=90) else date

    @api.model
    def _find_partner(self, name):
        name = clean(name)
        return self.env["res.partner"].search([("name", "=ilike", name)], limit=1) if name else self.env["res.partner"]

    @api.model
    def _find_model(self, name):
        """The car model for a name as people write it; a well-known one is added to the list when missing."""
        Model, k = self.env["ufi.car.model"].sudo(), key(name)
        if not k:
            return Model
        models_ = Model.search([])
        found = models_.filtered(lambda m: k in (key(m.name), key(m.make_id.name) + key(m.name)))[:1]
        if found:
            return found
        known = known_model(name)
        if not known:
            return Model
        make_name, model_name = known
        found = models_.filtered(lambda m: key(m.name) == key(model_name) and key(m.make_id.name) == key(make_name))[:1]
        if found:
            return found
        Make = self.env["ufi.car.make"].sudo()
        make = Make.search([("name", "=ilike", make_name)], limit=1) or Make.create({"name": make_name})
        return Model.create({"name": model_name, "make_id": make.id})

    @api.model
    def _find_port(self, name):
        name, Port = clean(name), self.env["ufi.port"]
        if not name:
            return Port
        port = Port.search(["|", ("name", "=ilike", name), ("code", "=ilike", name)], limit=1)
        if port:
            return port
        ports = Port.search([("country_id.name", "=ilike", name)])
        return ports if len(ports) == 1 else Port

    def _line_vals(self, row):
        car = self.env["ufi.vehicle"].search([("chassis_number", "=ilike", row["chassis"])], limit=1)
        place = clean(row.get("location")).lower()
        year = re.search(r"(19|20)\d\d", row.get("year") or "")
        inspection = clean(row.get("inspection")).lower()
        destination = clean(row.get("destination"))
        port = self._find_port(destination)
        return {
            "chassis_number": row["chassis"], "car_name": row.get("name") or False, "vehicle_id": car.id,
            "model_id": (car.model_id or self._find_model(row.get("name"))).id,
            "partner_id": (car.partner_id or self._find_partner(row.get("company"))).id,
            "company_name": row.get("company") or False,
            "consignee_name": row.get("consignee") or car.consignee_id.name or False,
            "year": int(year.group()) if year else car.year,
            "arrival_date": self._parse_date(row.get("arrival")),
            "destination": destination or False, "port_id": (car.destination_port_id or port).id,
            "inspection_needed": not inspection.startswith(("not req", "no", "n/a")),
            "papers": clean(row.get("papers")).lower() not in NO,
            "in_yard": "yard" in place or bool(car.current_stay_id),
            "fuel_type": car.fuel_type or guess_fuel(row["chassis"], row.get("name")),
            "container_number": row.get("container") or False, "seal_number": row.get("seal") or False,
        }

    # ------------------------------------------------------------------
    # 2. Save
    # ------------------------------------------------------------------
    def action_save(self):
        self.ensure_one()
        lines = self.line_ids.filtered(lambda l: not l.skip)
        if not lines:
            raise UserError("Every car is marked Skip.")
        bad = lines.filtered(lambda l: l.status == "problem")
        if bad:
            raise UserError("Complete these cars, or mark them Skip:\n"
                            + "\n".join(f"{l.chassis_number}: {l.note}" for l in bad))
        if self.booking_id:
            self._check_booking(lines)
        for line in lines:
            line._save_car(force_yard=bool(self.booking_id))
        if self.booking_id:
            self._load(lines)
            return {"type": "ir.actions.act_window_close"}
        cars = lines.vehicle_id
        return {"type": "ir.actions.act_window", "name": f"{len(cars)} cars from the list", "res_model": "ufi.vehicle",
                "view_mode": "list,kanban,form", "views": [[False, "list"], [False, "kanban"], [False, "form"]],
                "domain": [("id", "in", cars.ids)], "target": "main"}

    def _check_booking(self, lines):
        booking = self.booking_id
        if booking.state not in ("open", "vanning"):
            raise UserError(f"{booking.name} is not open for loading.")
        if booking.booking_type != "container":
            raise UserError("A loading list is for containers.")
        elsewhere = lines.vehicle_id.filtered(lambda c: c.booking_id and c.booking_id != booking)
        if elsewhere:
            raise UserError("Already on another booking: " + ", ".join(
                f"{c.chassis_number} ({c.booking_id.name})" for c in elsewhere))
        if self.new_customer_names and self.freight_price <= 0:
            raise UserError(f"Type the freight price per car for {self.new_customer_names}: "
                            "they are not on this booking yet.")

    def _load(self, lines):
        """Put each car in its container and mark it as loaded."""
        booking = self.booking_id
        new = lines.vehicle_id.partner_id - booking.customer_line_ids.partner_id
        if new:
            booking.customer_line_ids = [(0, 0, {"partner_id": p.id, "mode": "per_car",
                                                 "freight_price": self.freight_price}) for p in new]
        plain = lambda n: (n or "").replace(" ", "").replace("-", "").upper()
        for number in dict.fromkeys(lines.mapped("container_number")):
            group = lines.filtered(lambda l: l.container_number == number)
            boxes = booking.container_ids
            box = boxes.filtered(lambda b: number and plain(b.container_number) == plain(number))[:1]
            if not box and number:
                box = boxes.filtered(lambda b: not b.container_number and not b.loaded_count)[:1]
            if not box and not number and len(boxes) == 1:
                box = boxes
            if not box:
                raise UserError(
                    f"{booking.name} has no container {number} and no container without a number. Check the number, "
                    "or press Add a container first." if number else
                    "The list does not say which container these cars are in. Add a line "
                    "'Container Number: UFIU1234560' above them.")
            cars = group.vehicle_id
            places = len(box.vehicle_ids | cars)
            if places > 7:
                raise UserError(f"{number or box.name}: {places} cars do not fit in one container.")
            vals = {}
            if number and not box.container_number:
                vals["container_number"] = number
            if group[:1].seal_number and not box.seal_number:
                vals["seal_number"] = group[:1].seal_number
            if places > box.max_cars:
                vals["max_cars"] = places
            if vals:
                box.write(vals)
            cars.write({"booking_id": booking.id})
            for n, car in enumerate(cars.filtered(lambda c: not c.loaded), box.loaded_count + 1):
                car.write({"loaded": True, "loading_sequence": n, "container_id": box.id})
        if booking.state == "open":
            booking.state = "vanning"


class UfiCarPasteLine(models.TransientModel):
    _name = "ufi.car.paste.line"
    _description = "Car in a pasted list"

    wizard_id = fields.Many2one("ufi.car.paste", required=True, ondelete="cascade")
    chassis_number = fields.Char("Chassis number", required=True)
    vehicle_id = fields.Many2one("ufi.vehicle")
    car_name = fields.Char("Car in the list")
    model_id = fields.Many2one("ufi.car.model", "Make and model")
    partner_id = fields.Many2one("res.partner", "Customer")
    company_name = fields.Char()
    consignee_name = fields.Char("Consignee")
    year = fields.Integer()
    arrival_date = fields.Date("Arrival")
    destination = fields.Char("Destination in the list")
    port_id = fields.Many2one("ufi.port", "Port")
    inspection_needed = fields.Boolean("Inspection")
    papers = fields.Boolean("Export papers")
    in_yard = fields.Boolean("In yard")
    fuel_type = fields.Selection(FUEL, "Engine", default="normal")
    container_number = fields.Char("Container")
    seal_number = fields.Char()
    skip = fields.Boolean()
    status = fields.Selection([("new", "New"), ("known", "In the app"), ("problem", "To complete")],
                              compute="_compute_status")
    note = fields.Char(compute="_compute_status")

    def _owner(self):
        self.ensure_one()
        return self.vehicle_id.partner_id or self.partner_id or self.wizard_id.partner_id

    @api.depends("partner_id", "model_id", "vehicle_id", "wizard_id.partner_id", "company_name", "car_name")
    def _compute_status(self):
        for rec in self:
            missing = []
            if not rec._owner():
                missing.append(f"customer {rec.company_name} is not in the app, choose one" if rec.company_name
                               else "choose the customer")
            if not rec.model_id:
                missing.append(f"choose the model ({rec.car_name})" if rec.car_name else "choose the model")
            rec.status = "problem" if missing else ("known" if rec.vehicle_id else "new")
            rec.note = ", ".join(missing).capitalize() or False

    def _consignee(self):
        name = clean(self.consignee_name)
        if not name:
            return self.env["res.partner"]
        return self.wizard_id._find_partner(name) or self.env["res.partner"].sudo().create(
            {"name": name, "company_type": "company"})

    def _save_car(self, force_yard=False):
        """Create the car, or fill in what is still empty on a car that is already known."""
        self.ensure_one()
        consignee, owner = self._consignee(), self._owner()
        vals = {"make_id": self.model_id.make_id.id, "model_id": self.model_id.id, "year": self.year,
                "consignee_id": consignee.id if consignee != owner else False,
                "destination_port_id": (self.port_id or self.wizard_id.port_id or self.wizard_id.booking_id.pod_id).id}
        car = self.vehicle_id
        if car:
            car.write({k: v for k, v in vals.items() if v and not car[k]})
            if car.fuel_type != self.fuel_type:
                car.fuel_type = self.fuel_type
        else:
            car = self.vehicle_id = self.env["ufi.vehicle"].create(dict(
                vals, chassis_number=self.chassis_number, partner_id=owner.id, fuel_type=self.fuel_type,
                inspection_needed=self.inspection_needed))
        Stay = self.env["ufi.yard.stay"]
        yard = self.wizard_id.yard_id
        if car.state in ("new", "pickup") and yard:
            stay = Stay.search([("vehicle_id", "=", car.id), ("state", "=", "expected")], limit=1)
            if self.in_yard or force_yard:
                stay = stay or Stay.create({"vehicle_id": car.id, "yard_id": yard.id})
                stay.action_check_in()
                if self.arrival_date and self.arrival_date < fields.Date.context_today(self):
                    stay.checkin_date = datetime.combine(self.arrival_date, time(3))  # the parking days count from then
            elif self.arrival_date and not stay:
                Stay.create({"vehicle_id": car.id, "yard_id": yard.id, "expected_date": self.arrival_date})
        if self.papers and not car.export_papers_ready:
            car.action_papers_ready()
        return car
