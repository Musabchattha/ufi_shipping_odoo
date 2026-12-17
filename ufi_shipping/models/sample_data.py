"""Sample data so a new or test database does not show empty screens.

Loaded automatically only when the database was created with demo data. On any other test database an
administrator can load it, and remove it again, from Configuration > Accounts and defaults.
Every sample record is remembered under the ir.model.data module "ufi_sample", which is how
"Remove sample data" finds exactly these records and nothing else. No accounting entry is posted."""
import logging
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

SAMPLE_MODULE = "ufi_sample"
# removal order: children first
REMOVE_ORDER = [
    "ufi.house.bl", "ufi.bl", "ufi.complaint", "ufi.charge", "ufi.trip", "ufi.repair", "ufi.inspection", "ufi.yard.stay", "ufi.vehicle",
    "ufi.booking", "ufi.rate.sheet", "ufi.driver", "ufi.fleet.unit", "ufi.vessel", "ufi.yard", "ufi.car.model",
    "ufi.port", "res.partner",
]

CUSTOMERS = [
    ("cust_karachi", "Indus Auto Traders", "Karachi"),
    ("cust_mombasa", "Coastline Motors", "Mombasa"),
    ("cust_dar", "Kilimanjaro Car Imports", "Dar es Salaam"),
    ("cust_kampala", "Pearl Wheels", "Kampala"),
    ("cust_durban", "Zulu Coast Autos", "Durban"),
    ("cust_chittagong", "Bay of Bengal Motors", "Chittagong"),
]
PORTS = [("port_khi", "Karachi", "PKKHI", False), ("port_mba", "Mombasa", "KEMBA", True),
         ("port_dar", "Dar es Salaam", "TZDAR", True), ("port_dur", "Durban", "ZADUR", True),
         ("port_cgp", "Chittagong", "BDCGP", False)]
MODELS = [("toyota", "Corolla Fielder", "small"), ("toyota", "Prius", "small"), ("toyota", "Hiace", "large"),
          ("toyota", "Land Cruiser Prado", "large"), ("nissan", "Note", "small"), ("nissan", "X-Trail", "medium"),
          ("honda", "Fit", "small"), ("honda", "Vezel", "medium"), ("mazda", "Demio", "small"),
          ("subaru", "Forester", "medium")]
# chassis, customer, model index, colour, stage, days in yard, failed inspection, port
CARS = [
    ("NZE161-3051221", 0, 0, "White", "new", 0, False, "port_khi"),
    ("ZVW30-1873310", 1, 1, "Pearl", "new", 0, False, "port_mba"),
    ("E12-604177", 2, 4, "Silver", "pickup", 0, False, "port_dar"),
    ("GP5-1203345", 3, 6, "Blue", "pickup", 0, False, "port_mba"),
    ("KDH201-0098812", 1, 2, "White", "in_yard", 9, False, "port_mba"),
    ("NT32-512009", 2, 5, "Black", "in_yard", 3, True, "port_dar"),
    ("DJ3FS-301144", 4, 8, "Red", "in_yard", 12, False, "port_dur"),
    ("SJ5-045518", 4, 9, "Grey", "in_yard", 1, False, "port_dur"),
    ("RU1-1102931", 3, 7, "White", "ready", 6, False, "port_mba"),
    ("NZE161-3088410", 0, 0, "Silver", "ready", 4, False, "port_khi"),
    ("ZVW30-1900321", 0, 1, "White", "ready", 2, False, "port_khi"),
    ("GRJ150-0071122", 5, 3, "Black", "ready", 7, False, "port_cgp"),
    ("ZVW30-1912240", 1, 1, "Silver", "ready", 5, False, "port_mba"),
    ("KDH201-0101877", 1, 2, "Silver", "ready", 8, False, "port_mba"),
    ("E12-611290", 3, 4, "White", "ready", 3, True, "port_mba"),
    ("GP5-1219940", 3, 6, "Red", "vanned", 0, False, "port_mba"),
    ("NT32-520117", 3, 5, "White", "vanned", 0, False, "port_mba"),
    ("RU1-1110045", 3, 7, "Black", "customs", 0, False, "port_mba"),
    ("NZE161-3099001", 0, 0, "Grey", "bl", 0, False, "port_khi"),
    ("ZVW30-1920019", 0, 1, "Blue", "payment", 0, False, "port_khi"),
    ("DJ3FS-309912", 4, 8, "White", "transit", 0, False, "port_dur"),
    ("SJ5-050221", 4, 9, "Silver", "closed", 0, False, "port_dur"),
    ("ZVW30-1931187", 0, 1, "Black", "ready", 3, False, "port_khi"),
    ("NZE161-3102256", 5, 0, "White", "in_yard", 2, False, "port_khi"),
]


class UfiSampleData(models.AbstractModel):
    _name = "ufi.sample.data"
    _description = "UFI sample data"

    # ------------------------------------------------------------------
    def _remember(self, key, record):
        self.env["ir.model.data"].sudo().create({
            "module": SAMPLE_MODULE, "name": key, "model": record._name, "res_id": record.id, "noupdate": True})
        return record

    def _sample(self, key):
        return self.env.ref(f"{SAMPLE_MODULE}.{key}", raise_if_not_found=False) or self.env["ufi.inspection"]

    def _make(self, key, model, vals):
        return self._remember(key, self.env[model].create(vals))

    def _reuse_or_make(self, key, model, domain, vals):
        """Use a record the database already has (same port code, truck code ...) instead of a duplicate.
        A reused record is not sample data and is never removed."""
        existing = self.env[model].with_context(active_test=False).search(domain, limit=1)
        return existing or self._make(key, model, vals)

    @api.model
    def is_loaded(self):
        return bool(self.env["ir.model.data"].sudo().search_count([("module", "=", SAMPLE_MODULE)]))

    @api.model
    def load(self):
        if self.is_loaded():
            return False
        if not self.env.context.get("ufi_no_auto_confirm"):
            return self.with_context(ufi_no_auto_confirm=True).load()
        env = self.env
        now = fields.Datetime.now()
        today = fields.Date.context_today(self)
        ref = env.ref

        partners = {}
        for key, name, city in CUSTOMERS:
            partners[key] = self._make(key, "res.partner", {
                "name": name, "city": city, "is_company": True, "customer_rank": 1,
                "email": f"{key.split('_')[1]}@example.com"})
        carrier = self._make("carrier_blue", "res.partner", {
            "name": "Blue Horizon Container Line", "is_company": True, "ufi_is_carrier": True, "supplier_rank": 1})
        roro = self._make("carrier_roro", "res.partner", {
            "name": "Pacific RoRo Carriers", "is_company": True, "ufi_is_carrier": True, "supplier_rank": 1})
        inspector = self._make("inspector", "res.partner", {
            "name": "Export Vehicle Inspection Centre", "is_company": True, "ufi_is_inspection_company": True})
        auction = self._make("auction", "res.partner", {
            "name": "Yokohama Car Auction", "is_company": True, "ufi_is_auction_house": True})
        workshop = self._make("workshop", "res.partner", {"name": "Hodogaya Body Shop", "is_company": True})
        vendor = self._make("transport_vendor", "res.partner", {
            "name": "Kanagawa Drayage Co.", "is_company": True, "ufi_is_transport_vendor": True})

        ports = {key: self._reuse_or_make(key, "ufi.port", [("code", "=", code)],
                                          {"name": name, "code": code, "roro_service": rr})
                 for key, name, code, rr in PORTS}
        pol = self._reuse_or_make("port_yok", "ufi.port", [("code", "=", "JPYOK")],
                                  {"name": "Yokohama", "code": "JPYOK", "roro_service": True})
        vessel = self._make("vessel_1", "ufi.vessel", {"name": "Horizon Star", "carrier_id": carrier.id})
        vessel_rr = self._make("vessel_2", "ufi.vessel", {"name": "Pacific Highway", "carrier_id": roro.id,
                                                            "is_roro": True})
        yard = self._make("yard", "ufi.yard", {
            "name": "Daikoku Yard", "code": "DKY", "capacity": 120,
            "zone_ids": [(0, 0, {"name": z, "capacity": 40}) for z in ("A", "B", "C")]})
        models_ = [self._make(f"model_{i}", "ufi.car.model", {
            "name": name, "make_id": ref(f"ufi_shipping.make_{make}").id, "size": size})
            for i, (make, name, size) in enumerate(MODELS)]
        for i, (port, size, cost, price) in enumerate([
                ("port_mba", "40", 420000, 560000), ("port_khi", "40", 380000, 520000),
                ("port_dar", "40", 450000, 590000), ("port_dur", "20", 260000, 360000)]):
            self._make(f"rate_{i}", "ufi.rate.sheet", {
                "carrier_id": carrier.id, "port_id": ports[port].id, "container_size": size,
                "date_from": today - timedelta(days=30), "cost": cost, "price": price})

        truck = self._reuse_or_make("unit_tk", "ufi.fleet.unit", [("code", "=", "TK-11"), ("company_id", "=", env.company.id)], {
            "code": "TK-11", "unit_type": "rigid", "trailer_type": "car_carrier", "capacity_cars": 6,
            "plate": "Yokohama 100 a 11-11", "shaken_expiry": today + timedelta(days=200),
            "insurance_expiry": today + timedelta(days=20)})
        head = self._reuse_or_make("unit_th", "ufi.fleet.unit", [("code", "=", "TH-12"), ("company_id", "=", env.company.id)], {
            "code": "TH-12", "unit_type": "head", "plate": "Yokohama 100 a 12-12",
            "shaken_expiry": today + timedelta(days=300), "insurance_expiry": today + timedelta(days=300)})
        trailer = self._reuse_or_make("unit_tl", "ufi.fleet.unit", [("code", "=", "TL-13"), ("company_id", "=", env.company.id)], {
            "code": "TL-13", "unit_type": "trailer", "trailer_type": "chassis", "capacity_container": "40",
            "shaken_expiry": today + timedelta(days=300), "insurance_expiry": today + timedelta(days=300)})
        drivers = [self._make(f"driver_{i}", "ufi.driver", {
            "name": name, "phone": phone, "licence_number": f"30-{i}12-7781",
            "licence_expiry": today + timedelta(days=days)})
            for i, (name, phone, days) in enumerate([
                ("Kenji Sato", "+81 90 1111 2201", 400), ("Hiroshi Tanaka", "+81 90 1111 2202", 18),
                ("Aiko Yamada", "+81 90 1111 2203", 700)])]

        # cars -----------------------------------------------------------
        cars = []
        for i, (chassis, cust, model_i, color, stage, days, failed, port) in enumerate(CARS):
            model = models_[model_i]
            car = self._make(f"car_{i}", "ufi.vehicle", {
                "chassis_number": chassis, "partner_id": partners[CUSTOMERS[cust][0]].id,
                "make_id": model.make_id.id, "model_id": model.id, "year": 2015 + i % 7, "color": color,
                "lot_number": f"{40000 + i * 37}", "auction_house_id": auction.id,
                "purchase_status": "bought" if stage in ("new", "pickup") else "deregistered",
                "destination_port_id": ports[port].id,
                "export_papers_ready": stage not in ("new", "pickup", "in_yard"),
                "shipping_method": "roro" if i == 12 else "container",
            })
            if stage != "new":
                car.state = stage
            if stage in ("in_yard", "ready"):
                self._make(f"stay_{i}", "ufi.yard.stay", {
                    "vehicle_id": car.id, "yard_id": yard.id, "zone_id": yard.zone_ids[i % 3].id,
                    "slot": f"{'ABC'[i % 3]}-{i + 1:02d}", "state": "in",
                    "checkin_date": now - timedelta(days=days), "free_days": 5, "daily_rate": 1500})
            if stage not in ("new", "pickup"):
                self._make(f"insp_{i}", "ufi.inspection", {
                    "vehicle_id": car.id, "inspection_company_id": inspector.id,
                    "date": today - timedelta(days=max(days - 1, 0)),
                    "result": "failed" if failed else "passed",
                    "notes": "Radiation level above limit on rear bumper." if failed else False,
                    "vendor_fee": 6000, "customer_price": 9000})
            cars.append(car)
        expected = self._make("stay_expected", "ufi.yard.stay", {
            "vehicle_id": cars[3].id, "yard_id": yard.id, "state": "expected", "expected_date": today})
        expected.zone_id = yard.zone_ids[0]
        for i, (car_i, work, state, price, cost) in enumerate([
                (5, "Replace rear bumper", "in_progress", 45000, 30000),
                (6, "Fix scratches, polish", "draft", 18000, 11000),
                (8, "Replace windscreen", "done", 60000, 42000)]):
            self._make(f"repair_{i}", "ufi.repair", {
                "vehicle_id": cars[car_i].id, "name": work, "workshop_id": workshop.id, "state": state,
                "price": price, "expected_cost": cost,
                "inspection_id": self._sample(f"insp_{car_i}").id if car_i in (5, 8) else False})
        # car 8 shows the full loop: failed, windscreen replaced, re-inspection passed
        first = self._sample("insp_8")
        first.write({"result": "failed", "notes": "Cracked windscreen, not allowed for export.",
                     "date": today - timedelta(days=5)})
        self._make("insp_8_re", "ufi.inspection", {
            "vehicle_id": cars[8].id, "inspection_company_id": inspector.id, "previous_id": first.id,
            "date": today - timedelta(days=2), "result": "passed", "vendor_fee": 3000, "customer_price": 4500})

        # bookings -------------------------------------------------------
        def booking(key, vals, customers, car_idx):
            vals = dict(vals, carrier_id=vals.get("carrier_id", carrier.id), pol_id=pol.id)
            rec = self._make(key, "ufi.booking", vals)
            for partner_key, mode, price in customers:
                rec.customer_line_ids = [(0, 0, {"partner_id": partners[partner_key].id, "mode": mode,
                                                 "freight_price": price, "vanning_price": 15000,
                                                 "doc_fee": 8000})]
            for idx in car_idx:
                cars[idx].booking_id = rec
            return rec

        booking("bkg_spec", {"carrier_reference": "BHL-77120", "vessel_id": vessel.id, "voyage": "112W",
                             "pod_id": ports["port_khi"].id, "etd": today + timedelta(days=16),
                             "eta": today + timedelta(days=40), "cutoff": now + timedelta(days=12),
                             "container_size": "40", "carrier_cost": 380000, "suggested_price": 520000,
                             "state": "open"}, [], [])
        booking("bkg_khi", {"carrier_reference": "BHL-77031", "vessel_id": vessel.id, "voyage": "110W",
                            "pod_id": ports["port_khi"].id, "etd": today + timedelta(days=5),
                            "eta": today + timedelta(days=29), "cutoff": now + timedelta(days=1, hours=6),
                            "container_size": "40", "carrier_cost": 380000, "suggested_price": 520000,
                            "max_cars": 6, "state": "open", "depot": "Honmoku D5",
                            "release_number": "RL-55120"},
                [("cust_karachi", "per_car", 95000)], [9, 10])
        booking("bkg_mba", {"carrier_reference": "BHL-76990", "vessel_id": vessel.id, "voyage": "108W",
                            "pod_id": ports["port_mba"].id, "etd": today + timedelta(days=9),
                            "eta": today + timedelta(days=35), "cutoff": now + timedelta(days=6),
                            "container_size": "40hc", "carrier_cost": 420000, "suggested_price": 560000,
                            "state": "vanning", "container_number": "UFIU 884512 8",
                            "release_number": "RL-55002"},
                [("cust_mombasa", "per_car", 90000), ("cust_kampala", "per_car", 92000)],
                [4, 8, 13, 14, 15, 16])
        booking("bkg_cgp", {"carrier_reference": "BHL-77188", "pod_id": ports["port_cgp"].id,
                            "etd": today + timedelta(days=20), "eta": today + timedelta(days=44),
                            "cutoff": now + timedelta(days=15), "container_size": "20", "max_cars": 3,
                            "carrier_cost": 240000, "state": "draft"}, [], [])
        sailed = booking("bkg_sailed", {
            "carrier_reference": "BHL-76501", "vessel_id": vessel.id, "voyage": "104W",
            "pod_id": ports["port_khi"].id, "etd": today - timedelta(days=6), "eta": today + timedelta(days=18),
            "cutoff": now - timedelta(days=9), "container_size": "40", "max_cars": 4, "carrier_cost": 380000,
            "container_number": "UFIU 220871 3", "seal_number": "SL-993120", "state": "shipped",
            "bl_number": "BHLKHI2611042", "bl_issued": True, "export_papers_done": True,
            "container_out_date": today - timedelta(days=14), "container_return_date": today - timedelta(days=9),
            "customer_free_days": 7}, [("cust_karachi", "whole", 520000)], [18, 19])
        rr = booking("bkg_roro", {"booking_type": "roro", "carrier_id": roro.id, "carrier_reference": "PRC-1209",
                                  "vessel_id": vessel_rr.id, "voyage": "V31", "pod_id": ports["port_mba"].id,
                                  "etd": today + timedelta(days=11), "eta": today + timedelta(days=33),
                                  "cutoff": now + timedelta(days=8), "max_cars": 0, "carrier_cost": 0,
                                  "state": "open"}, [("cust_mombasa", "per_car", 135000)], [12])
        for idx in (15, 16, 18, 19):
            cars[idx].loaded = True
        for car in cars:
            if car.loaded and car.booking_id.container_ids and not car.container_id:
                car.container_id = car.booking_id.container_ids[:1]
        master = self._make("bl_sailed", "ufi.bl", {"name": sailed.bl_number, "container_ids": [(6, 0, sailed.container_ids.ids)],
                                          "state": "issued", "issue_date": today - timedelta(days=6)})
        master.with_context(ufi_no_notify=True).action_make_house()
        for i, house in enumerate(master.house_ids):
            self._remember(f"house_bl_{i}", house)
        for idx, fee, state in ((15, 12340, "to_claim"), (16, 9870, "to_claim"), (19, 11200, "claimed"),
                                (20, 13550, "received"), (21, 10420, "received")):
            vals = {"recycle_fee": fee, "recycle_refund_state": state}
            if state != "to_claim":
                vals.update(recycle_claim_date=today - timedelta(days=20))
            if state == "received":
                vals.update(recycle_refund_date=today - timedelta(days=4), recycle_refund_amount=fee)
            cars[idx].write(vals)

        # trips ----------------------------------------------------------
        start = fields.Datetime.to_datetime(today) + timedelta(hours=7)
        self._make("trip_pickup", "ufi.trip", {
            "trip_type": "pickup", "driver_id": drivers[0].id, "date_start": start + timedelta(hours=1),
            "date_end": start + timedelta(hours=5), "state": "planned", "outbound_travel": "train",
            "line_ids": [(0, 0, {"vehicle_id": cars[2].id, "from_location": "Yokohama Car Auction",
                                 "to_yard_id": yard.id, "charge": 12000}),
                         (0, 0, {"vehicle_id": cars[3].id, "from_location": "Yokohama Car Auction",
                                 "to_yard_id": yard.id, "charge": 12000})]})
        self._make("trip_truck", "ufi.trip", {
            "trip_type": "truck", "driver_id": drivers[1].id, "truck_id": truck.id,
            "date_start": start, "date_end": start + timedelta(hours=6), "state": "on_way",
            "line_ids": [(0, 0, {"vehicle_id": cars[i].id, "from_location": "Tokyo auction",
                                 "to_location": "Daikoku Yard", "charge": 18000}) for i in (6, 7)],
            "cost_ids": [(0, 0, {"cost_type": "fuel", "amount": 14500, "unit_id": truck.id}),
                         (0, 0, {"cost_type": "toll", "amount": 6200, "unit_id": truck.id})]})
        bkg_mba = ref(f"{SAMPLE_MODULE}.bkg_mba")
        self._make("trip_drayage", "ufi.trip", {
            "trip_type": "drayage", "operator": "own", "driver_id": drivers[2].id, "head_id": head.id,
            "trailer_id": trailer.id, "booking_id": bkg_mba.id, "date_start": start + timedelta(hours=2),
            "date_end": start + timedelta(hours=10), "state": "planned", "customer_charge": 38000,
            "leg_ids": [(0, 0, {"leg_type": "1_empty", "from_location": "Honmoku D5", "to_location": "Daikoku Yard",
                                "container_number": bkg_mba.container_number, "release_number": "RL-55002",
                                "vendor_charge": 0})]})
        self._make("trip_done", "ufi.trip", {
            "trip_type": "truck", "operator": "vendor", "vendor_id": vendor.id,
            "date_start": start - timedelta(days=3), "date_end": start - timedelta(days=3, hours=-5),
            "state": "done",
            "line_ids": [(0, 0, {"vehicle_id": cars[i].id, "from_location": "Nagoya auction",
                                 "to_location": "Daikoku Yard", "charge": 22000}) for i in (4, 5)],
            "cost_ids": [(0, 0, {"cost_type": "vendor", "amount": 30000})]})

        # lines to invoice and complaints --------------------------------
        Charge = env["ufi.charge"]
        for i, (stype, car_i, price, name) in enumerate([
                ("inspection", 4, 9000, None), ("inspection", 8, 9000, None), ("repair", 8, 60000, "Windscreen"),
                ("transport", 4, 22000, None), ("transport", 5, 22000, None), ("pickup", 9, 12000, None),
                ("inspection", 18, 9000, None), ("parking", 6, 10500, "Parking 7 days after 5 free days")]):
            car = cars[car_i]
            charge = Charge._create_for(stype, car.partner_id, price, vehicle=car, name=name)
            if charge:
                self._remember(f"charge_{i}", charge)
                charge.date = today - timedelta(days=3 + i * 6)
        cats = ["complaint_cat_damage", "complaint_cat_delay", "complaint_cat_documents"]
        for i, (cust, car_i, subject, stage, hours_ago) in enumerate([
                ("cust_dar", 5, "Scratch on rear bumper after pickup", "in_progress", 60),
                ("cust_mombasa", 4, "When will my Hiace be loaded?", "new", 3),
                ("cust_karachi", 18, "Need copy of B/L before payment", "resolved", 120)]):
            complaint = self._make(f"complaint_{i}", "ufi.complaint", {
                "subject": subject, "partner_id": partners[cust].id, "vehicle_id": cars[car_i].id,
                "category_id": ref(f"ufi_shipping.{cats[i]}").id, "stage": stage})
            complaint.sla_deadline = now - timedelta(hours=hours_ago) + timedelta(hours=48)
        _logger.info("UFI sample data loaded")
        return True

    @api.model
    def unload(self):
        data = self.env["ir.model.data"].sudo().search([("module", "=", SAMPLE_MODULE)])
        by_model, kept = {}, []
        for row in data:
            by_model.setdefault(row.model, []).append(row.res_id)
        for model in REMOVE_ORDER + [m for m in by_model if m not in REMOVE_ORDER]:
            ids = by_model.get(model)
            if not ids:
                continue
            records = self.env[model].sudo().with_context(active_test=False).browse(ids).exists()
            if model == "ufi.charge" and records.filtered("invoice_line_id"):
                raise UserError("Some sample lines were already invoiced. Delete those invoices first.")
            if model == "ufi.trip":
                records.write({"state": "cancel"})
            if model == "ufi.booking":
                self.env["ufi.vehicle"].sudo().search([("booking_id", "in", records.ids)]).booking_id = False
                records.write({"state": "cancel"})
            # stays, charges and trips created by the flow for sample cars go too
            if model == "ufi.vehicle":
                self.env["ufi.charge"].sudo().search([("vehicle_id", "in", records.ids)]).unlink()
                self.env["ufi.yard.stay"].sudo().search([("vehicle_id", "in", records.ids)]).unlink()
                self.env["ufi.trip.line"].sudo().search([("vehicle_id", "in", records.ids)]).unlink()
            try:
                with self.env.cr.savepoint():
                    records.unlink()
            except Exception:  # noqa: BLE001 - some records are used by real work: remove one by one
                for rec in records:
                    try:
                        with self.env.cr.savepoint():
                            rec.unlink()
                    except Exception:  # noqa: BLE001
                        # used by real records (e.g. the sample yard now holds real cars): keep it as real data
                        kept.append(f"{rec._description}: {rec.display_name}")
        data.unlink()
        if kept:
            _logger.info("UFI sample data removed; kept because real records use them: %s", ", ".join(kept))
        else:
            _logger.info("UFI sample data removed")
        return kept or True


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    ufi_sample_loaded = fields.Boolean(compute="_compute_ufi_sample_loaded")

    def _compute_ufi_sample_loaded(self):
        loaded = self.env["ufi.sample.data"].is_loaded()
        for rec in self:
            rec.ufi_sample_loaded = loaded

    def _ufi_check_admin(self):
        if not self.env.user.has_group("ufi_shipping.group_ufi_admin"):
            raise UserError("Only a UFI administrator can load or remove sample data.")

    def action_ufi_load_sample(self):
        self._ufi_check_admin()
        self.env["ufi.sample.data"].sudo().load()
        self.env.company.sudo()._ufi_setup_wip_accounts()  # a test database is ready to try the whole flow
        return {"type": "ir.actions.client", "tag": "reload"}

    def action_ufi_remove_sample(self):
        self._ufi_check_admin()
        kept = self.env["ufi.sample.data"].sudo().unload()
        reload = {"type": "ir.actions.client", "tag": "reload"}
        if isinstance(kept, list):
            return {"type": "ir.actions.client", "tag": "display_notification", "params": {
                "title": "Sample data removed", "sticky": True, "type": "warning", "next": reload,
                "message": "Kept because your own records use them: " + ", ".join(kept)}}
        return reload
