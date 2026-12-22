from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon


class UfiCommon(AccountTestInvoicingCommon):
    """Company, accounts, customers and cars shared by the test classes."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids = [Command.link(cls.env.ref("ufi_shipping.group_ufi_admin").id)]
        env = cls.env
        company = cls.company_data["company"]
        Account = env["account.account"]
        cls.wip = Account.create({"name": "Shipment costs in progress", "code": "149001",
                                  "account_type": "asset_current"})
        cls.freight_cost = Account.create({"name": "Ocean freight cost", "code": "500001",
                                           "account_type": "expense_direct_cost"})
        cls.unrecovered = Account.create({"name": "Penalties and dead freight", "code": "500007",
                                          "account_type": "expense_direct_cost"})
        company.write({
            "ufi_wip_account_id": cls.wip.id,
            "ufi_freight_cost_account_id": cls.freight_cost.id,
            "ufi_unrecovered_account_id": cls.unrecovered.id,
            "ufi_wip_journal_id": cls.company_data["default_journal_misc"].id,
            "ufi_parking_free_days": 5,
            "ufi_parking_rate": 1000,
        })
        Partner = env["res.partner"]
        cls.cust_a = Partner.create({"name": "Tokyo Investments", "email": "a@example.com"})
        cls.cust_b = Partner.create({"name": "Uni Tokyo"})
        cls.cust_c = Partner.create({"name": "Karachi Motors"})
        cls.carrier = Partner.create({"name": "JAAFlogi", "ufi_is_carrier": True})
        cls.eaa = Partner.create({"name": "EAA", "ufi_is_inspection_company": True})
        cls.port = env["ufi.port"].create({"name": "Karachi", "code": "TSTKHI"})
        cls.yard = env["ufi.yard"].create({"name": "Main yard"})
        cls.make = env.ref("ufi_shipping.make_toyota")
        cls.model = env["ufi.car.model"].create({"name": "Corolla", "make_id": cls.make.id})
        cls.truck = env["ufi.fleet.unit"].create({"code": "TK-03", "unit_type": "rigid", "capacity_cars": 6,
                                                  "trailer_type": "car_carrier"})
        cls.head = env["ufi.fleet.unit"].create({"code": "TH-02", "unit_type": "head"})
        cls.trailer = env["ufi.fleet.unit"].create({"code": "TL-05", "unit_type": "trailer",
                                                    "trailer_type": "car_carrier", "capacity_cars": 6})
        cls.driver = env["ufi.driver"].create({"name": "Sato"})
        cls.driver2 = env["ufi.driver"].create({"name": "Tanaka"})

    # helpers -------------------------------------------------------------
    def _car(self, partner, chassis, in_yard=True, days_ago=1):
        car = self.env["ufi.vehicle"].create({
            "chassis_number": chassis, "partner_id": partner.id, "make_id": self.make.id,
            "model_id": self.model.id, "destination_port_id": self.port.id, "export_papers_ready": True})
        if in_yard:
            stay = self.env["ufi.yard.stay"].create({"vehicle_id": car.id, "yard_id": self.yard.id})
            stay.action_check_in(slot="A-1")
            stay.checkin_date = fields.Datetime.now() - timedelta(days=days_ago)
        return car

    def _booking(self, **vals):
        values = {"carrier_id": self.carrier.id, "carrier_reference": "JAAF-123", "pod_id": self.port.id,
                  "cutoff": fields.Datetime.now() + timedelta(days=5), "container_size": "40"}
        values.update(vals)
        return self.env["ufi.booking"].create(values)

    def _scan(self, booking, chassis):
        self.env["ufi.vanning.scan"].create({"booking_id": booking.id, "chassis_number": chassis}).action_scan()

    def _post_carrier_bill_to_wip(self, booking, amount):
        bill = self.env["account.move"].create({
            "move_type": "in_invoice", "partner_id": self.carrier.id,
            "invoice_date": fields.Date.today(),
            "invoice_line_ids": [Command.create({
                "name": f"Freight {booking.carrier_reference}", "quantity": 1, "price_unit": amount,
                "account_id": self.wip.id, "tax_ids": [Command.clear()], "ufi_booking_id": booking.id})],
        })
        bill.action_post()
        return bill


@tagged("post_install", "-at_install")
class TestUfiFlow(UfiCommon):

    def test_numbers(self):
        trip = self.env["ufi.trip"].create({"trip_type": "truck"})
        pickup = self.env["ufi.trip"].create({"trip_type": "pickup"})
        dray = self.env["ufi.trip"].create({"trip_type": "drayage"})
        yy = fields.Date.today().strftime("%y")
        self.assertTrue(trip.name.startswith(f"TRP-{yy}-"))
        self.assertTrue(pickup.name.startswith(f"PU-{yy}-"))
        self.assertTrue(dray.name.startswith(f"DRY-{yy}-"))
        self.assertTrue(self.driver.code.startswith("DRV-"))
        self.assertTrue(self._booking().name.startswith(f"BKG-{yy}-"))

    def test_shared_container_wip_invoice_profit(self):
        booking = self._booking(max_cars=7)
        booking.action_confirm()
        self._post_carrier_bill_to_wip(booking, 70000)
        self.assertAlmostEqual(booking.wip_balance, 70000)

        booking.customer_line_ids = [
            Command.create({"partner_id": self.cust_a.id, "mode": "per_car", "freight_price": 20000}),
            Command.create({"partner_id": self.cust_b.id, "mode": "per_car", "freight_price": 20000,
                            "doc_fee": 3000}),
        ]
        cars = self._car(self.cust_a, "CHA1", days_ago=9) | self._car(self.cust_a, "CHA2") \
            | self._car(self.cust_a, "CHA3") | self._car(self.cust_b, "CHB1") | self._car(self.cust_b, "CHB2")
        self._car(self.cust_c, "CHC1")  # other customer: must not be proposed
        booking.action_propose_cars()
        self.assertEqual(booking.vehicle_ids, cars)
        self.assertEqual(booking.free_places, 2)

        with self.assertRaises(UserError):
            self._scan(booking, "CHC1")  # not on the plan
        for chassis in ("CHA1", "CHA2", "CHA3", "CHB1"):
            self._scan(booking, chassis)
        booking.write({"container_number": "MSKU1234567", "seal_number": "S-99"})
        with self.assertRaises(UserError):
            booking.action_close_vanning()  # CHB2 not scanned
        self._scan(booking, "CHB2")
        booking.action_close_vanning()

        self.assertEqual(set(cars.mapped("state")), {"vanned"})
        self.assertFalse(any(cars.mapped("current_stay_id")))
        freight = booking.charge_ids.filtered(lambda c: c.service_type == "freight")
        self.assertEqual(len(freight), 5)
        self.assertEqual(freight.product_id.ufi_container_size, "40")
        self.assertEqual(len(booking.charge_ids.filtered(lambda c: c.service_type == "doc_fee")), 1)
        # 70000 / 7 places = 10000 per place, 5 loaded
        self.assertAlmostEqual(booking.wip_balance, 20000)
        booking.action_sail()
        self.assertAlmostEqual(booking.wip_balance, 0)

        invoices = booking.charge_ids.action_create_invoices()
        moves = self.env["account.move"].search(invoices["domain"])
        self.assertEqual(len(moves), 2)
        self.assertEqual(set(booking.charge_ids.mapped("state")), {"invoiced"})
        with self.assertRaises(UserError):
            booking.charge_ids.action_create_invoices()  # a line can be invoiced only once
        inv_a = moves.filtered(lambda m: m.partner_id == self.cust_a)
        self.assertEqual(len(inv_a.invoice_line_ids.filtered(lambda l: l.display_type == "line_section")), 3)
        moves.action_post()

        self.env.flush_all()
        booking.invalidate_recordset()
        self.assertAlmostEqual(booking.revenue, 103000)
        self.assertAlmostEqual(booking.cost, 70000)
        self.assertAlmostEqual(booking.profit, 33000)
        car = cars.filtered(lambda c: c.chassis_number == "CHA1")
        self.assertAlmostEqual(car.revenue, 20000)
        self.assertAlmostEqual(car.cost, 10000)

        # B/L: unpaid invoices block release for non-admins
        booking.bl_number = "BL-1"
        booking.action_export_done()
        booking.action_issue_bl()
        self.assertEqual(set(cars.mapped("state")), {"bl"})
        ops_user = self.env["res.users"].create({
            "name": "Ops", "login": "ops_user",
            "group_ids": [Command.set([self.env.ref("ufi_shipping.group_ufi_operations").id,
                                       self.env.ref("account.group_account_invoice").id])],
            "company_id": self.env.company.id, "company_ids": [Command.set(self.env.company.ids)]})
        with self.assertRaises(UserError):
            booking.with_user(ops_user).action_release_bl()
        with self.assertRaises(UserError):
            booking.action_release_bl()  # nobody has paid: never released by accident, not even by an admin
        booking.house_bl_ids.action_release_early()  # admin approves early release
        self.assertEqual(booking.bl_release_approved_by, self.env.user)
        self.assertEqual(set(cars.mapped("state")), {"transit"})
        with self.assertRaises(UserError):
            booking.action_done()  # the parking line of CHA1 is not invoiced yet
        booking.action_ui_invoice()
        booking.action_guide_confirm_invoices()
        booking.action_done()
        self.assertEqual(set(cars.mapped("state")), {"closed"})

    def test_booking_rules(self):
        booking = self._booking(max_cars=4)
        booking.action_confirm()
        with self.assertRaises(ValidationError):
            booking.customer_line_ids = [Command.create({"partner_id": self.cust_a.id, "freight_price": 0})]
        booking.customer_line_ids = [Command.create({"partner_id": self.cust_a.id, "mode": "whole",
                                                     "freight_price": 150000})]
        with self.assertRaises(ValidationError):
            booking.customer_line_ids = [Command.create({"partner_id": self.cust_b.id, "freight_price": 1})]
        cars = self.env["ufi.vehicle"]
        for i in range(5):
            cars |= self._car(self.cust_a, f"W{i}")
        with self.assertRaises(ValidationError):
            cars.write({"booking_id": booking.id})
        with self.assertRaises(ValidationError):
            self._car(self.cust_b, "NOTCUST").booking_id = booking
        with self.assertRaises(ValidationError):
            self._booking(max_cars=8)

    def test_failed_inspection_still_loads(self):
        booking = self._booking(max_cars=2)
        booking.action_confirm()
        booking.customer_line_ids = [Command.create({"partner_id": self.cust_a.id, "mode": "whole",
                                                     "freight_price": 150000, "vanning_price": 20000})]
        car = self._car(self.cust_a, "FAIL1")
        insp = self.env["ufi.inspection"].create({"vehicle_id": car.id, "inspection_company_id": self.eaa.id,
                                                  "customer_price": 5000})
        insp.action_set_failed()
        self.assertTrue(car.inspection_failed)
        self.assertEqual(insp.charge_id.amount, 5000)
        car.booking_id = booking
        self.assertEqual(booking.failed_inspection_count, 1)
        self._scan(booking, "FAIL1")
        booking.write({"container_number": "C1", "seal_number": "S1"})
        booking.action_close_vanning()
        self.assertEqual(car.state, "vanned")
        # whole container: freight and vanning once per container, no car on the line
        whole = booking.charge_ids.filtered(lambda c: c.service_type in ("freight", "vanning"))
        self.assertEqual(len(whole), 2)
        self.assertFalse(whole.vehicle_id)
        # no WIP posted: release is skipped with a note, nothing breaks
        self.assertAlmostEqual(booking.wip_balance, 0)

    def test_truck_trip_split_and_availability(self):
        cars = [self._car(p, f"T{i}", in_yard=False)
                for i, p in enumerate([self.cust_a, self.cust_a, self.cust_b, self.cust_b, self.cust_c])]
        start = fields.Datetime.now()
        trip = self.env["ufi.trip"].create({
            "trip_type": "truck", "driver_id": self.driver.id, "truck_id": self.truck.id,
            "date_start": start, "date_end": start + timedelta(hours=5),
            "line_ids": [Command.create({"vehicle_id": c.id, "charge": 8000, "to_yard_id": self.yard.id})
                         for c in cars],
            "cost_ids": [Command.create({"cost_type": "fuel", "amount": 5000}),
                         Command.create({"cost_type": "toll", "amount": 2500})],
        })
        trip.action_plan()
        self.assertEqual(len(self.env["ufi.yard.stay"].search([("source_trip_id", "=", trip.id)])), 5)
        self.assertAlmostEqual(trip.line_ids[0].cost_share, 1500)
        # second trip for the same truck at the same time is blocked
        with self.assertRaises(ValidationError):
            self.env["ufi.trip"].create({
                "trip_type": "truck", "driver_id": self.driver2.id, "truck_id": self.truck.id,
                "date_start": start + timedelta(hours=1), "date_end": start + timedelta(hours=3),
                "line_ids": [Command.create({"vehicle_id": cars[0].id})]}).action_plan()
        trip.action_picked_up()
        # gate check-in of all cars delivers the trip
        for car in cars:
            self.env["ufi.yard.checkin"].create({"chassis_number": car.chassis_number,
                                                 "yard_id": self.yard.id}).action_check_in()
        # the last gate check-in finishes the trip and makes its lines to invoice (no Delivered / Done press)
        self.assertEqual(trip.state, "done")
        self.assertEqual(len(trip.charge_ids), 5)
        self.assertEqual(trip.charge_ids.partner_id, self.cust_a | self.cust_b | self.cust_c)
        self.assertEqual(set(c.state for c in cars), {"in_yard"})

    def test_expired_shaken_and_coupling(self):
        self.trailer.shaken_expiry = fields.Date.today() - timedelta(days=1)
        car = self._car(self.cust_a, "EXP1", in_yard=False)
        trip = self.env["ufi.trip"].create({
            "trip_type": "truck", "driver_id": self.driver.id, "head_id": self.head.id,
            "trailer_id": self.trailer.id, "line_ids": [Command.create({"vehicle_id": car.id})]})
        with self.assertRaises(ValidationError):
            trip.action_plan()
        self.trailer.shaken_expiry = False
        trip.action_plan()
        self.assertEqual(self.trailer.trip_count, 1)

    def test_pickup_marks_car(self):
        car = self.env["ufi.vehicle"].create({"chassis_number": "PU1", "partner_id": self.cust_a.id,
                                              "make_id": self.make.id, "model_id": self.model.id})
        trip = self.env["ufi.trip"].create({
            "trip_type": "pickup", "driver_id": self.driver.id, "outbound_travel": "train",
            "line_ids": [Command.create({"vehicle_id": car.id, "charge": 6000, "to_yard_id": self.yard.id})],
            "cost_ids": [Command.create({"cost_type": "travel", "amount": 3000}),
                         Command.create({"cost_type": "plates", "amount": 750, "vehicle_id": car.id})]})
        trip.action_plan()
        trip.action_picked_up()
        self.assertEqual(car.state, "pickup")
        self.assertAlmostEqual(trip.line_ids.cost_share, 3750)

    def test_make_model_required(self):
        car = self.env["ufi.vehicle"].create({"chassis_number": "NOMAKE", "partner_id": self.cust_a.id})
        with self.assertRaises(UserError):
            car.state = "in_yard"

    def test_yard_parking_unexpected_duplicate(self):
        car = self._car(self.cust_a, "PARK1", days_ago=8)
        car.current_stay_id.action_check_out()
        charge = car.charge_ids.filtered(lambda c: c.service_type == "parking")
        self.assertEqual(charge.quantity, 3)
        self.assertAlmostEqual(charge.amount, 3000)
        # unexpected car is flagged, duplicate refused
        self.env["ufi.yard.checkin"].create({"chassis_number": "NEW1", "yard_id": self.yard.id,
                                             "partner_id": self.cust_b.id, "make_id": self.make.id,
                                             "model_id": self.model.id}).action_check_in()
        new_car = self.env["ufi.vehicle"].search([("chassis_number", "=", "NEW1")])
        self.assertTrue(new_car.current_stay_id.unexpected)
        with self.assertRaises(UserError):
            self.env["ufi.yard.checkin"].create({"chassis_number": "NEW1", "yard_id": self.yard.id}).action_check_in()

    def test_demurrage(self):
        booking = self._booking(max_cars=2, customer_free_days=7, demurrage_rate=5000,
                                container_out_date=fields.Date.today() - timedelta(days=10),
                                container_return_date=fields.Date.today())
        booking.action_confirm()
        booking.customer_line_ids = [
            Command.create({"partner_id": self.cust_a.id, "freight_price": 1}),
            Command.create({"partner_id": self.cust_b.id, "freight_price": 1})]
        (self._car(self.cust_a, "D1") | self._car(self.cust_b, "D2")).write({"booking_id": booking.id})
        booking.action_create_demurrage()
        dem = booking.charge_ids.filtered(lambda c: c.service_type == "demurrage")
        self.assertAlmostEqual(sum(dem.mapped("amount")), 15000)
        self.assertEqual(dem.partner_id, self.cust_a | self.cust_b)

    def test_roro(self):
        booking = self._booking(booking_type="roro", max_cars=0)
        booking.action_confirm()
        booking.customer_line_ids = [Command.create({"partner_id": self.cust_a.id, "freight_price": 90000})]
        car = self._car(self.cust_a, "RORO1")
        car.write({"shipping_method": "roro", "booking_id": booking.id})
        with self.assertRaises(UserError):
            booking.action_close_vanning()
        car.terminal_receipt = "TR-1"
        booking.action_close_vanning()
        self.assertEqual(car.state, "vanned")
        self.assertEqual(booking.charge_ids.service_type, "roro_freight")

    def test_driver_sees_own_trips(self):
        user = self.env["res.users"].create({
            "name": "Driver Sato", "login": "drv_sato",
            "group_ids": [Command.set([self.env.ref("ufi_shipping.group_ufi_driver").id])],
            "company_id": self.env.company.id, "company_ids": [Command.set(self.env.company.ids)]})
        self.driver.user_id = user
        mine = self.env["ufi.trip"].create({"trip_type": "pickup", "driver_id": self.driver.id})
        self.env["ufi.trip"].create({"trip_type": "pickup", "driver_id": self.driver2.id})
        self.assertEqual(self.env["ufi.trip"].with_user(user).search([]), mine)
        with self.assertRaises(AccessError):
            self.env["ufi.booking"].with_user(user).create({"carrier_id": self.carrier.id, "pod_id": self.port.id, "cutoff": fields.Datetime.now() + timedelta(days=7)})

    def test_complaint_sla(self):
        cat = self.env.ref("ufi_shipping.complaint_cat_delay")
        c = self.env["ufi.complaint"].create({"subject": "Late", "partner_id": self.cust_a.id,
                                              "category_id": cat.id})
        self.assertTrue(c.name.startswith("CMP-"))
        self.assertTrue(c.sla_deadline)
        c.sla_deadline = fields.Datetime.now() - timedelta(hours=1)
        self.assertTrue(c.overdue)
        self.env["ufi.complaint"]._cron_alert_overdue()
        self.assertTrue(c.activity_ids)

    def test_booking_guide_six_steps(self):
        """The booking guide walks the six container steps and its Money lines follow WIP -> cost.
        A carrier bill confirmed after the container closed is released at once (nothing left in WIP)."""
        booking = self._booking(max_cars=4)
        booking.carrier_cost = 400000

        def steps():
            booking.invalidate_recordset()
            return [(n, h) for n, h in enumerate([booking.guide_h1, booking.guide_h2, booking.guide_h3,
                                                  booking.guide_h4, booking.guide_h5, booking.guide_h6], 1)]

        # a booking saved with its carrier booking number is confirmed at once (no Confirm press)
        self.assertEqual(booking.state, "open")
        self.assertIn("o_ufi_g_done", booking.guide_h1)
        self.assertIn("nothing is posted", booking.guide_h1)
        draft = self._booking(carrier_reference=False)
        self.assertEqual((draft.state, draft.guide_current), ("draft", 1))
        draft.carrier_reference = "LATER-1"
        self.assertEqual(draft.state, "open")
        booking.invalidate_recordset()
        # the shipping line's invoice comes later: it never blocks the next step
        self.assertEqual(booking.guide_current, 3)
        self.assertIn("o_ufi_g_wait", booking.guide_h2)
        self.assertEqual(booking.guide_bill_state, "none")
        # step 3: one button records the empty container at the yard (drayage leg 1)
        booking.action_guide_empty_arrived()
        self.assertEqual(booking.container_out_date, fields.Date.context_today(booking))
        self.assertEqual(booking.drayage_trip_ids.leg_ids.filtered(lambda l: l.leg_type == "1_empty").state, "done")
        # load one car and close the container without a confirmed carrier bill
        booking.customer_line_ids = [Command.create({"partner_id": self.cust_a.id, "freight_price": 150000})]
        car = self._car(self.cust_a, "GD1")
        car.booking_id = booking
        self._scan(booking, "GD1")
        booking.write({"container_number": "GDC1", "seal_number": "GS1"})
        booking.action_close_vanning()
        booking.invalidate_recordset()
        self.assertIn("o_ufi_g_late", booking.guide_h2, "The carrier bill is left behind: still to do")
        self.assertEqual(booking.guide_current, 5)
        self.assertIn("not confirmed", booking.guide_h4)
        # the bill arrives late: confirming it releases one car's share into cost at once
        bill = self.env["account.move"].browse(booking.action_create_carrier_bill()["res_id"])
        self.assertTrue(bill.invoice_date)
        bill.action_post()
        booking.invalidate_recordset()
        self.assertEqual(booking.guide_bill_state, "posted")
        self.assertAlmostEqual(booking.wip_balance, 300000)  # 3 empty places still in WIP
        self.assertAlmostEqual(booking.wip_per_place, 100000)
        self.assertIn("100,000", booking.guide_h4)
        # step 5: container back at port, papers, sail: unused space leaves WIP
        booking.action_guide_container_returned()
        self.assertTrue(booking.container_return_date)
        booking.action_export_done()
        booking.bl_number = "GD-BL"
        booking.action_issue_bl()
        booking.action_sail()
        booking.invalidate_recordset()
        self.assertAlmostEqual(booking.wip_balance, 0)
        self.assertIn("unused space", booking.guide_h5)
        self.assertIn("300,000", booking.guide_h5)
        self.assertEqual(booking.guide_current, 6)
        # step 6: invoice and release, then close
        booking.action_ui_invoice()
        invoice = booking._ui_moves().filtered(lambda m: m.move_type == "out_invoice")
        self.assertTrue(invoice)
        invoice.action_post()
        booking.house_bl_ids.action_release_early()
        booking.action_done()
        booking.invalidate_recordset()
        self.assertEqual(booking.guide_current, 7)
        self.assertTrue(all("o_ufi_g_done" in h for _n, h in steps()))
        self.assertIn("gross profit", booking.guide_h6)

    def test_one_bl_covers_several_containers(self):
        """One B/L joins two containers: issued and released for both at once; cars roll up from both."""
        bookings = self.env["ufi.booking"]
        for i in (1, 2):
            booking = self._booking(max_cars=2, carrier_reference=f"BLM-{i}")
            booking.action_confirm()
            booking.customer_line_ids = [Command.create({"partner_id": self.cust_a.id, "freight_price": 100000})]
            car = self._car(self.cust_a, f"BLM-CAR{i}")
            car.booking_id = booking
            self._scan(booking, f"BLM-CAR{i}")
            booking.write({"container_number": f"CONT{i}", "seal_number": f"S{i}"})
            booking.action_close_vanning()
            bookings |= booking
        # the guide sends the operator to Make B/L, which starts a B/L with this container on it
        action = bookings[0].action_guide_bl()
        self.assertEqual(action["context"]["default_container_ids"], [(6, 0, bookings[0].container_ids.ids)])
        bl = self.env["ufi.bl"].create({"name": "BL-MULTI-1",
                                        "container_ids": [Command.set(bookings.container_ids.ids)]})
        self.assertEqual(bl.booking_ids, bookings)
        self.assertEqual((bl.container_count, bl.car_count, bl.carrier_id), (2, 2, self.carrier))
        self.assertEqual(bl.container_list, "CONT1, CONT2")
        with self.assertRaises(UserError):
            bl.action_issue()  # export papers not done yet
        bookings.action_export_done()
        bl.action_issue()
        self.assertTrue(all(bookings.mapped("bl_issued")))
        self.assertEqual(set(bookings.mapped("bl_number")), {"BL-MULTI-1"})
        self.assertEqual(set(bookings.vehicle_ids.mapped("state")), {"bl"})
        house = bl.house_ids
        self.assertEqual(len(house), 1, "One customer, one B/L, over both containers")
        self.assertEqual(house.vehicle_ids, bookings.vehicle_ids)
        self.assertEqual(set(bookings.vehicle_ids.mapped("bl_number")), {house.name})
        self.assertFalse(house.paid)
        house.action_release_early()
        self.assertEqual(bl.state, "released")
        self.assertTrue(all(bookings.mapped("bl_released")))
        self.assertEqual(house.released_early_by, self.env.user)
        # one B/L cannot mix destination ports
        other_port = self.env["ufi.port"].create({"name": "Other", "code": "TSTOTH"})
        other = self._booking(pod_id=other_port.id, carrier_reference="BLM-X")
        other.action_confirm()
        with self.assertRaises(ValidationError):
            self.env["ufi.bl"].create({"name": "BL-MIX",
                                       "container_ids": [Command.set((bookings[0] | other).container_ids.ids)]})

    def test_master_and_customer_bls(self):
        """The shipping line's master B/L covers the container; each customer gets a B/L for their own cars,
        released when that customer has paid, while the others stay held."""
        booking = self._booking(max_cars=5, carrier_reference="HBL-1")
        booking.action_confirm()
        booking.customer_line_ids = [Command.create({"partner_id": self.cust_a.id, "freight_price": 100000}),
                                     Command.create({"partner_id": self.cust_b.id, "freight_price": 90000})]
        for partner, chassis in ((self.cust_a, "HB1"), (self.cust_a, "HB2"), (self.cust_b, "HB3")):
            self._car(partner, chassis).booking_id = booking
            self._scan(booking, chassis)
        booking.write({"container_number": "HBLU1234567", "seal_number": "S9"})
        booking.action_close_vanning()
        booking.bl_number = "LINE-001"
        booking.action_guide_issue_bl()
        master = booking.bl_ids
        self.assertEqual((master.name, master.state, master.house_summary), ("LINE-001", "issued", "0 of 2"))
        house_a = master.house_ids.filtered(lambda h: h.partner_id == self.cust_a)
        house_b = master.house_ids.filtered(lambda h: h.partner_id == self.cust_b)
        self.assertEqual(set(house_a.vehicle_ids.mapped("chassis_number")), {"HB1", "HB2"})
        self.assertEqual(house_b.vehicle_ids.chassis_number, "HB3")
        self.assertNotEqual(house_a.name, house_b.name)
        self.assertEqual(house_a.consignee_id, self.cust_a)
        self.assertEqual(house_a.vehicle_ids[0].bl_number, house_a.name)
        # the printed B/L shows this customer's cars only, and is no valid original while it is held
        render = lambda h: self.env["ir.actions.report"]._render_qweb_html("ufi_shipping.report_house_bl", h.ids)[0].decode()
        page = render(house_a)
        self.assertIn("NOT RELEASED", page)
        self.assertIn("HB1", page)
        self.assertIn("Part of container", page)
        for secret in ("HB3", self.cust_b.name, "LINE-001", "ORIGINAL 1"):
            self.assertNotIn(secret, page)
        # customer A pays: only A's B/L is released
        booking.action_ui_invoice()
        invoices = booking._ui_moves().filtered(lambda m: m.move_type == "out_invoice")
        invoices.action_post()
        inv_a = invoices.filtered(lambda m: m.partner_id == self.cust_a)
        self.env["account.payment.register"].with_context(
            active_model="account.move", active_ids=inv_a.ids).create({})._create_payments()
        self.env.invalidate_all()
        self.assertTrue(house_a.paid)
        self.assertFalse(house_b.paid)
        with self.assertRaises(UserError):
            house_b.action_release()
        booking.action_release_bl()
        self.assertEqual((house_a.state, house_b.state, master.state), ("released", "issued", "issued"))
        self.assertFalse(booking.bl_released)
        self.assertEqual(set(house_a.vehicle_ids.mapped("state")), {"payment"})
        self.assertEqual(house_b.vehicle_ids.state, "bl")
        self.assertIn("1 of 2", booking.guide_h6)
        page = render(house_a)
        self.assertIn("ORIGINAL 1 of 3", page)
        self.assertIn("ORIGINAL 3 of 3", page)
        with self.assertRaises(UserError):
            master.action_cancel()
        # the last one, early: recorded, and the master follows
        house_b.action_release_early()
        self.assertEqual(house_b.released_early_by, self.env.user)
        self.assertFalse(house_a.released_early_by)
        self.assertEqual(master.state, "released")
        self.assertTrue(booking.bl_released)

    def test_customer_bl_split_and_cancel(self):
        """One B/L per car for a customer with several buyers; a cancelled B/L frees its cars for a new one."""
        booking = self._booking(max_cars=3, carrier_reference="HBL-2")
        booking.action_confirm()
        booking.customer_line_ids = [Command.create({"partner_id": self.cust_a.id, "freight_price": 100000})]
        for chassis in ("SP1", "SP2", "SP3"):
            self._car(self.cust_a, chassis).booking_id = booking
            self._scan(booking, chassis)
        booking.write({"container_number": "SPLU1234567", "seal_number": "S9"})
        booking.action_close_vanning()
        booking.bl_number = "LINE-002"
        booking.action_guide_issue_bl()
        master = booking.bl_ids
        master.house_ids.action_split()
        self.env.invalidate_all()
        houses = master.house_ids
        self.assertEqual([len(h.vehicle_ids) for h in houses], [1, 1, 1])
        self.assertEqual(set(houses.mapped("state")), {"issued"})
        self.assertEqual(set(booking.vehicle_ids.mapped("bl_number")), set(houses.mapped("name")))
        houses[0].action_cancel()
        self.assertEqual(master.missing_car_count, 1)
        (houses[1] | houses[2]).action_release_early()
        self.assertFalse(booking.bl_released, "One car has no B/L yet")
        self.assertEqual(master.state, "issued")
        master.action_make_house()
        self.assertEqual(master.missing_car_count, 0)
        booking.house_bl_ids.filtered(lambda h: h.state == "issued").action_release_early()
        self.assertEqual(master.state, "released")
        # a car cannot go on another customer's B/L
        with self.assertRaises(ValidationError):
            self._car(self.cust_b, "SPX").house_bl_id = houses[1]

    def test_booking_with_several_containers(self):
        """One booking, two containers: cars are scanned into a container, each needs its own number and seal,
        WIP is shared over all places, and a B/L can take one container of this booking plus one of another."""
        self.assertEqual(len(self._booking().container_ids), 1, "A container booking starts with one container")
        booking = self._booking(max_cars=2, carrier_reference="SEV-1")
        booking.action_add_container()
        box1, box2 = booking.container_ids
        box2.max_cars = 3
        self.assertEqual((booking.container_count, booking.max_cars), (2, 5))
        booking.action_confirm()
        self._post_carrier_bill_to_wip(booking, 500000)
        booking.customer_line_ids = [Command.create({"partner_id": self.cust_a.id, "freight_price": 120000})]
        cars = [self._car(self.cust_a, f"SEV{i}") for i in range(3)]
        for car in cars:
            car.booking_id = booking
        scan = self.env["ufi.vanning.scan"].with_context(default_booking_id=booking.id)
        with self.assertRaises(UserError):
            scan.create({"booking_id": booking.id, "chassis_number": "SEV0", "container_id": False}).action_scan()
        scan.create({"booking_id": booking.id, "chassis_number": "SEV0", "container_id": box1.id}).action_scan()
        scan.create({"booking_id": booking.id, "chassis_number": "SEV1", "container_id": box2.id}).action_scan()
        scan.create({"booking_id": booking.id, "chassis_number": "SEV2", "container_id": box2.id}).action_scan()
        self.assertEqual((box1.loaded_count, box2.loaded_count), (1, 2))
        box1.write({"container_number": "AAAU1111111", "seal_number": "S-A"})
        with self.assertRaises(UserError):
            booking.action_close_vanning()  # second container has no number / seal yet
        box2.write({"container_number": "BBBU2222222", "seal_number": "S-B"})
        self.assertEqual(booking.container_number, "AAAU1111111, BBBU2222222")
        booking.action_close_vanning()
        self.assertEqual(booking.state, "closed")
        self.assertEqual(cars[1].container_number, "BBBU2222222")
        # 500,000 over 5 places = 100,000 per place; 3 cars loaded, 2 places stay in WIP until sailing
        self.assertAlmostEqual(booking.wip_per_place, 100000)
        self.assertAlmostEqual(booking.wip_balance, 200000)
        self.assertIn("2 containers", booking.space_summary)
        # a B/L across bookings: container 2 of this booking + the container of another booking
        other = self._booking(max_cars=1, carrier_reference="SEV-2")
        other.action_confirm()
        bl = self.env["ufi.bl"].create({"name": "BL-SEV", "container_ids": [Command.set((box2 | other.container_ids).ids)]})
        self.assertEqual(bl.booking_ids, booking | other)
        self.assertEqual(bl.car_count, 2, "Only the cars in the containers on the B/L")
        booking.action_export_done()
        other.write({"state": "closed", "export_papers_done": True})
        bl.action_issue()
        self.assertFalse(booking.bl_issued, "Container 1 is not on an issued B/L yet")
        bl2 = self.env["ufi.bl"].create({"name": "BL-SEV-2", "container_ids": [Command.set(box1.ids)]})
        bl2.action_issue()
        self.assertTrue(booking.bl_issued)
        self.assertEqual(booking.bl_number, "BL-SEV, BL-SEV-2")

    # drayage ---------------------------------------------------------------
    def _drayage_setup(self):
        self.vendor = self.env["res.partner"].create({"name": "Drayage Co", "ufi_is_transport_vendor": True})
        self.dray_cost = self.env["account.account"].create({
            "name": "Drayage cost", "code": "500006", "account_type": "expense_direct_cost"})
        self.env["ufi.charge"]._find_product("drayage").property_account_expense_id = self.dray_cost

    def _loaded_booking(self, partner, chassis, number, places=1):
        booking = self._booking(max_cars=places, carrier_reference=f"REF-{chassis}")
        booking.customer_line_ids = [Command.create({"partner_id": partner.id, "freight_price": 150000})]
        car = self._car(partner, chassis)
        car.booking_id = booking
        self._scan(booking, chassis)
        booking.write({"container_number": number, "seal_number": "S1"})
        return booking, car

    def _vendor_bill(self):
        wizard = self.env["ufi.vendor.bill.wizard"].create({
            "kind": "transport", "vendor_id": self.vendor.id, "date_from": fields.Date.today() - timedelta(days=2)})
        bill = self.env["account.move"].browse(wizard.action_create()["res_id"])
        bill.invoice_date = fields.Date.today()
        return bill

    def _cost_on(self, car, account):
        return sum(self.env["account.move.line"].search([
            ("ufi_vehicle_id", "=", car.id), ("account_id", "=", account.id),
            ("parent_state", "=", "posted")]).mapped("balance"))

    def test_drayage_finishes_with_its_moves(self):
        """The moves are pressed on the booking only: the trip closes by itself, and a late price is still billed."""
        self._drayage_setup()
        booking, _car = self._loaded_booking(self.cust_a, "DR9", "DRAY0000009")
        box = booking.container_ids
        box.action_empty_arrived()
        trip = booking.drayage_trip_ids
        self.assertEqual(trip.state, "draft")
        self.assertIn("in the yard", trip.next_step)
        booking.action_close_vanning()
        booking.action_guide_container_returned()
        self.assertEqual(trip.state, "done")
        self.assertFalse(trip.charge_ids)
        trip.customer_charge = 38000
        self.assertEqual(trip.charge_ids.mapped("price_unit"), [38000])

    def test_usual_prices(self):
        """The prices on the service list fill in new work; what is typed on the job wins."""
        Charge = self.env["ufi.charge"]
        for service, price in (("inspection", 9000), ("transport", 22000), ("drayage", 38000), ("vanning", 7000),
                               ("doc_fee", 3000)):
            Charge._find_product(service).list_price = price
        Charge._find_product("inspection").standard_price = 6000
        car = self._car(self.cust_a, "UP1")
        inspection = self.env["ufi.inspection"].create({"vehicle_id": car.id, "inspection_company_id": self.eaa.id})
        self.assertEqual((inspection.customer_price, inspection.vendor_fee), (9000, 6000))
        with Form(self.env["ufi.trip"].with_context(default_trip_type="truck")) as form:
            with form.line_ids.new() as line:
                line.vehicle_id = car
            with form.line_ids.new() as line:
                line.vehicle_id = self._car(self.cust_b, "UP2")
                line.charge = 15000
        self.assertEqual(form.record.line_ids.mapped("charge"), [22000, 15000])
        booking = self._booking()
        booking.customer_line_ids = [Command.create({"partner_id": self.cust_a.id, "freight_price": 150000})]
        self.assertEqual((booking.customer_line_ids.vanning_price, booking.customer_line_ids.doc_fee), (7000, 3000))
        booking.container_ids.action_empty_arrived()
        self.assertEqual(booking.drayage_trip_ids.customer_charge, 38000)

    def test_one_arrival_per_car(self):
        """Checking a car in closes every other line that still expects it."""
        car = self._car(self.cust_a, "EX1", in_yard=False)
        first, second = self.env["ufi.yard.stay"].create([{"vehicle_id": car.id, "yard_id": self.yard.id}] * 2)
        first.action_check_in()
        self.assertEqual((first.state, second.state), ("in", "cancel"))

    def test_trip_planned_end(self):
        """A new trip is not late at once, and a start in the future moves its end along."""
        start = fields.Datetime.now() + timedelta(days=3)
        trip = self.env["ufi.trip"].create({"trip_type": "truck", "date_start": start})
        self.assertGreater(trip.date_end, start)
        self.assertGreater(self.env["ufi.trip"].create({"trip_type": "truck"}).date_end, fields.Datetime.now())

    def test_drayage_one_container(self):
        """Empty in, cars loaded, the same trip takes the loaded container to port."""
        self._drayage_setup()
        booking, car = self._loaded_booking(self.cust_a, "DR1", False)
        trip = self.env["ufi.trip"].create({
            "trip_type": "drayage", "booking_id": booking.id, "operator": "vendor", "vendor_id": self.vendor.id,
            "customer_charge": 38000, "cost_ids": [Command.create({"cost_type": "vendor", "amount": 30000})]})
        empty, loaded = trip.leg_ids
        self.assertEqual((empty.leg_type, loaded.leg_type), ("1_empty", "2_loaded"))
        trip.action_plan()
        trip.action_picked_up()
        empty.container_number = "DRAY0000001"
        empty.action_done()
        self.assertEqual(booking.container_number, "DRAY0000001")
        self.assertTrue(booking.container_out_date)
        with self.assertRaises(UserError):
            trip.action_delivered()  # the container is not loaded and closed yet
        booking.action_close_vanning()
        self.assertEqual(len(trip.leg_ids), 2, "The loaded move is not added twice")
        self.assertEqual(loaded.container_number, "DRAY0000001")
        trip.action_delivered()
        self.assertEqual((trip.state, loaded.state), ("done", "done"))
        self.assertTrue(booking.container_return_date)
        self.assertEqual(trip.charge_ids.mapped("price_unit"), [38000])
        # the vendor's bill goes to WIP and, as the container is closed, straight on to the car
        bill = self._vendor_bill()
        self.assertEqual(bill.invoice_line_ids.account_id, self.wip)
        bill.action_post()
        self.assertAlmostEqual(booking.wip_balance, 0)
        self.assertAlmostEqual(self._cost_on(car, self.dray_cost), 30000)

    def test_drayage_combined(self):
        """Loaded container out and an empty one back on one truck: two bookings, the cost is shared."""
        self._drayage_setup()
        first, car_a = self._loaded_booking(self.cust_a, "CB1", "LOAD0000001", places=2)
        self._post_carrier_bill_to_wip(first, 200000)
        first.action_close_vanning()
        self.assertAlmostEqual(first.wip_balance, 100000)  # one empty place
        second = self._booking(max_cars=1, carrier_reference="CB-2", depot="Honmoku")
        own = second._create_drayage_trip(["1_empty", "2_loaded"])
        action = first.action_plan_combined_drayage()
        trip = self.env["ufi.trip"].with_context(**action["context"]).create({
            "operator": "vendor", "vendor_id": self.vendor.id, "customer_charge": 20000,
            "empty_customer_charge": 25000,
            "cost_ids": [Command.create({"cost_type": "vendor", "amount": 40000})]})
        with self.assertRaises(UserError):
            trip.action_plan()  # the second booking is missing
        trip.empty_booking_id = second
        trip.leg_ids.unlink()
        trip.leg_ids = [Command.create(vals) for vals in trip._drayage_default_legs()]
        loaded, empty = trip.leg_ids
        self.assertEqual((loaded.leg_type, loaded.booking_id), ("2_loaded", first))
        self.assertEqual((empty.leg_type, empty.booking_id, empty.from_location), ("1_empty", second, "Honmoku"))
        self.assertIn(trip, second.drayage_trip_ids)
        self.assertEqual(second.drayage_count, 2)
        empty.extra_fees = 1000
        empty.container_number = "EMPT0000002"
        self.assertEqual(trip._booking_costs(), {first: 20000, second: 21000})
        trip.action_plan()
        self.assertEqual(own.leg_ids.mapped("leg_type"), ["2_loaded"], "The empty move is not planned twice")
        trip.action_picked_up()
        trip.action_delivered()
        self.assertTrue(first.container_return_date)
        self.assertFalse(first.container_out_date)
        self.assertTrue(second.container_out_date)
        self.assertFalse(second.container_return_date)
        self.assertEqual(second.container_number, "EMPT0000002")
        self.assertEqual(trip.charge_ids.booking_id, first, "The second container has no cars yet")
        bill = self._vendor_bill()
        self.assertEqual(len(bill.invoice_line_ids), 2)
        bill.action_post()
        # first: closed, so its share leaves WIP at once. 10,000 per place, one of two places loaded
        self.assertAlmostEqual(self._cost_on(car_a, self.dray_cost), 10000)
        self.assertAlmostEqual(self._cost_on(car_a, self.freight_cost), 100000, msg="Freight is not shared out again")
        self.assertAlmostEqual(first.wip_balance, 110000)
        # second: still filling, so its share waits in WIP
        self.assertAlmostEqual(second.wip_balance, 21000)
        second.customer_line_ids = [Command.create({"partner_id": self.cust_b.id, "freight_price": 150000})]
        car_b = self._car(self.cust_b, "CB2")
        car_b.booking_id = second
        self._scan(second, "CB2")
        second.seal_number = "S2"
        second.action_close_vanning()
        self.assertAlmostEqual(second.wip_balance, 0)
        self.assertAlmostEqual(self._cost_on(car_b, self.dray_cost), 21000)
        charge = trip.charge_ids.filtered(lambda c: c.booking_id == second)
        self.assertEqual((charge.partner_id, charge.price_unit), (self.cust_b, 25000))

    def test_drayage_form(self):
        """Choosing the kind of trip and the bookings fills the container moves on screen."""
        first, _car = self._loaded_booking(self.cust_a, "FR1", "LOAD0000009")
        first.action_close_vanning()
        second = self._booking(max_cars=1, carrier_reference="FR-2")
        action = first.action_plan_combined_drayage()
        with Form(self.env["ufi.trip"].with_context(**action["context"])) as form:
            form.empty_booking_id = second
            form.driver_id = self.driver
        trip = form.record
        self.assertEqual(trip.leg_ids.mapped("leg_type"), ["2_loaded", "1_empty"])
        self.assertEqual(trip.leg_ids.mapped("booking_id"), first | second)
        trip.action_plan()
        self.assertEqual(trip.state, "planned")

    def test_one_booking_number_several_containers(self):
        """Booking number received for 3 containers; each empty one comes in on its own truck and date."""
        with Form(self.env["ufi.booking"]) as form:
            form.carrier_id = self.carrier
            form.pod_id = self.port
            form.carrier_reference = "MAEU-3BOX"
            form.cutoff = fields.Datetime.now() + timedelta(days=7)
            form.container_count = 3
        booking = form.record
        self.assertEqual((booking.state, len(booking.container_ids), booking.container_count), ("open", 3, 3))
        self.assertEqual(booking.max_cars, 21)
        one, two, three = booking.container_ids
        booking.action_create_drayage()
        booking.action_create_drayage()  # a second press makes no double trips
        trips = booking.drayage_trip_ids
        self.assertEqual(len(trips), 3, "One truck per empty container")
        self.assertEqual(trips.leg_ids.container_id, booking.container_ids)
        for trip in trips:
            self.assertEqual(len(trip.leg_ids.container_id), 1, "In empty and out loaded: the same container")
        # the first two arrive, with their own numbers
        leg = one._drayage_legs("1_empty")
        leg.container_number = "AAAU0000001"
        leg.action_done()
        two.container_number = "BBBU0000002"
        two.action_empty_arrived()
        two.action_empty_arrived()
        self.assertEqual(len(booking.drayage_trip_ids), 3)
        self.assertEqual(one.container_number, "AAAU0000001")
        self.assertTrue(one.empty_in_date and two.empty_in_date)
        self.assertFalse(three.empty_in_date)
        self.assertEqual((booking.empty_arrived_count, booking.all_empty_arrived), (2, False))
        self.assertIn("2 of 3", booking.guide_h3)
        one.empty_in_date = fields.Date.today() - timedelta(days=10)
        self.assertEqual(booking.container_out_date, one.empty_in_date)
        # the third is not needed after all
        with self.assertRaises(ValidationError):
            booking.container_count = 1
        self.env.invalidate_all()
        three.leg_ids.trip_id.action_cancel()
        three.unlink()
        self.assertEqual(booking.container_count, 2)
        self.assertTrue(booking.all_empty_arrived)
        # container 1 is loaded and sealed: it goes to port while container 2 is still being filled
        booking.customer_line_ids = [Command.create({"partner_id": self.cust_a.id, "freight_price": 100000})]
        cars = [self._car(self.cust_a, f"MB{i}") for i in range(2)]
        for car in cars:
            car.booking_id = booking
        scan = self.env["ufi.vanning.scan"]
        scan.create({"booking_id": booking.id, "chassis_number": "MB0", "container_id": one.id}).action_scan()
        trip1 = one._own_trip()
        trip1.write({"driver_id": self.driver.id, "customer_charge": 30000})
        trip1.action_plan()
        trip1.action_picked_up()
        with self.assertRaises(UserError):
            trip1.action_delivered()
        self.env.invalidate_all()
        one.seal_number = "S1"
        trip1.action_delivered()
        self.assertTrue(one.returned_date)
        self.assertFalse(booking.container_return_date, "Container 2 is still here")
        self.assertEqual(trip1.charge_ids.vehicle_id, cars[0], "Only the car in that container pays")
        scan.create({"booking_id": booking.id, "chassis_number": "MB1", "container_id": two.id}).action_scan()
        two.seal_number = "S2"
        booking.action_close_vanning()
        # container 2 goes out and brings back an empty one for another booking
        other = self._booking(max_cars=1, carrier_reference="MB-OTHER")
        action = booking.action_plan_combined_drayage()
        combined = self.env["ufi.trip"].with_context(**action["context"]).create({
            "driver_id": self.driver2.id, "empty_booking_id": other.id})
        self.assertEqual(combined.leg_ids.mapped("container_id"), two | other.container_ids)
        combined.action_plan()
        self.assertFalse((two._drayage_legs("2_loaded") - combined.leg_ids), "Taken over from its own trip")
        combined.action_picked_up()
        combined.action_delivered()
        self.assertTrue(booking.container_return_date and other.container_out_date)
        # demurrage counts the free days of each container
        booking.write({"customer_free_days": 7, "demurrage_rate": 1000})
        self.env.invalidate_all()
        self.assertEqual(booking.container_days, 10)
        booking.action_create_demurrage()
        self.assertEqual(sum(booking.charge_ids.filtered(
            lambda c: c.service_type == "demurrage").mapped("price_unit")), 3000)

    def test_containers_by_country(self):
        """Five containers for Kenya: the country view says how many are at each stage."""
        kenya, uganda, pakistan = (self.env.ref(f"base.{c}") for c in ("ke", "ug", "pk"))
        # only ports made here count for these countries
        self.env["ufi.port"].search([("country_id", "in", (kenya | uganda | pakistan).ids)]).write({"country_id": False})
        mombasa = self.env["ufi.port"].create({"name": "Mombasa test", "code": "KETST"})
        self.assertEqual(mombasa.country_id, kenya, "The port code starts with the country")
        karachi = self.env["ufi.port"].create({"name": "Karachi test", "code": "PKTST"})
        with Form(self.env["ufi.booking"]) as form:
            form.carrier_id = self.carrier
            form.destination_country_id = kenya
            self.assertEqual(form.pod_id, mombasa, "The only port of the country is chosen")
            form.pod_id = karachi
            self.assertEqual(form.destination_country_id, pakistan)
            form.destination_country_id = kenya
            self.assertEqual(form.pod_id, mombasa)
            form.carrier_reference = "KE-5"
            form.cutoff = fields.Datetime.now() + timedelta(days=9)
            form.container_count = 5
        booking = form.record
        boxes = booking.container_ids
        self.assertEqual(boxes.destination_country_id, kenya)

        def counts(country=kenya):
            self.env.flush_all()
            self.env["ufi.destination.report"].invalidate_model()  # a new screen reads it fresh
            line = self.env["ufi.destination.report"].search([("destination_country_id", "=", country.id)])
            return (line.total, line.to_collect, line.in_yard, line.ready, line.at_port, line.sailed)
        self.assertEqual(counts(), (5, 5, 0, 0, 0, 0))
        booking.customer_line_ids = [Command.create({"partner_id": self.cust_a.id, "freight_price": 100000})]
        for i, box in enumerate(boxes[:2]):
            box.action_empty_arrived()
            self._car(self.cust_a, f"KE{i}").booking_id = booking
            self.env["ufi.vanning.scan"].create({
                "booking_id": booking.id, "chassis_number": f"KE{i}", "container_id": box.id}).action_scan()
            self.assertEqual(box.stage, "in_yard")
            box.write({"container_number": f"KENU000000{i}", "seal_number": "S"})
            self.assertEqual(box.stage, "ready")
        boxes[2].action_empty_arrived()
        boxes[0]._record_move("2_loaded")
        # 2 still to collect, 1 in the yard for vanning, 1 ready for drayage, 1 dropped at the port
        self.assertEqual(counts(), (5, 2, 1, 1, 1, 0))
        line = self.env["ufi.destination.report"].search([("destination_country_id", "=", kenya.id)])
        self.assertEqual(self.env["ufi.booking.container"].search(line.action_open_containers()["domain"]), boxes)
        self.assertIn("Sealed containers to take to the port", [t["text"] for t in self.env["ufi.home"]._todo()])
        # Uganda has no port: it keeps its own country although the ship goes to Mombasa
        with Form(self.env["ufi.booking"]) as form:
            form.carrier_id = self.carrier
            form.pod_id = mombasa
            form.destination_country_id = uganda
            form.carrier_reference = "UG-1"
            form.cutoff = fields.Datetime.now() + timedelta(days=9)
        self.assertEqual((form.record.destination_country_id, form.record.pod_id), (uganda, mombasa))
        self.assertEqual(counts(uganda), (1, 1, 0, 0, 0, 0))
        self.assertEqual(counts()[0], 5)
        form.record.action_cancel()
        self.assertEqual(counts(uganda)[0], 0)
