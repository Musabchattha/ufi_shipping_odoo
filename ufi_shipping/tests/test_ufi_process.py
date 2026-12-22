from datetime import timedelta

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from odoo.addons.ufi_shipping.models.process import container_number_problem

from .test_ufi_flow import UfiCommon


def _iso(prefix, digits):
    """A container number with the right check digit, for tests."""
    for d in range(10):
        if not container_number_problem(f"{prefix}{digits}{d}"):
            return f"{prefix}{digits}{d}"
    raise AssertionError("no check digit found")


@tagged("post_install", "-at_install")
class TestUfiProcesses(UfiCommon):
    """1.14: Booking, Drayage, Parking, Vanning and Invoice and B/L as separate, connected processes."""

    def _sealed_booking(self, chassis="NZE161-0000001", **vals):
        """A confirmed booking whose one container is in the yard, loaded and sealed by Vanning."""
        booking = self._booking(**vals)
        box = booking.container_ids
        box.action_empty_arrived()
        vanning = box.vanning_id
        car = self._car(self.cust_a, chassis)
        vanning.with_context(ufi_vanning_id=vanning.id).scan_chassis = chassis
        vanning.action_scan()
        vanning.container_number = _iso("MSCU", "100214")
        vanning.seal_number = "SL-1"
        vanning.action_seal()
        return booking, box, vanning, car

    def test_booking_confirm_needs_cutoff_and_makes_lines(self):
        jp = self.env.ref("base.jp")
        pol = self.env["ufi.port"].create({"name": "Yokohama", "code": "TSTYOK", "country_id": jp.id})
        booking = self._booking(cutoff=False, pol_id=pol.id, container_count=3)
        self.assertEqual(booking.state, "draft", "no cut-off: not confirmed by itself")
        self.assertEqual(booking.source_country_id, jp)
        with self.assertRaises(UserError):
            booking.action_confirm()
        booking.cutoff = fields.Datetime.now() + timedelta(days=6)
        self.assertEqual(booking.state, "open")
        self.assertEqual(len(booking.container_ids), 3)
        self.assertEqual(set(booking.container_ids.mapped("process_stage")), {"pickup"})
        self.assertIn("waiting for a trip", booking.container_ids[0].now_in)
        self.assertTrue(booking.process_containers_html)
        self.assertEqual(booking.booked_by_id, self.env.user)

    def test_empty_arrival_opens_vanning_waiting(self):
        booking = self._booking()
        box = booking.container_ids
        self.assertFalse(box.vanning_id)
        box.action_empty_arrived()
        self.assertEqual(box.vanning_id.state, "waiting")
        self.assertTrue(box.vanning_id.name.startswith("VAN-"))
        self.assertEqual(box.vanning_id.carrier_reference, "JAAF-123", "booking number, never a container number")
        self.assertEqual(box.process_stage, "waiting")
        self.assertIn("choose a position", box.now_in)
        box.yard_position = "K-01"
        self.assertIn("K-01", box.now_in)

    def test_vanning_loads_parked_cars_and_seals(self):
        booking = self._booking()
        box = booking.container_ids
        box.action_empty_arrived()
        vanning = box.vanning_id
        ok = self._car(self.cust_a, "NZE161-0000011")
        failed = self._car(self.cust_b, "NZE161-0000012")
        self.env["ufi.inspection"].create({"vehicle_id": failed.id, "inspection_company_id": self.eaa.id}).action_set_failed()
        away = self._car(self.cust_c, "NZE161-0000013", in_yard=False)
        self.assertIn(ok, vanning.candidate_ids)
        self.assertNotIn(away, vanning.candidate_ids, "only parked cars are offered")
        with self.assertRaises(UserError):
            vanning._load(away)
        ok.with_context(ufi_vanning_id=vanning.id).action_vanning_load()
        self.assertTrue(ok.loaded)
        self.assertEqual(ok.container_id, box)
        self.assertEqual(ok.current_stay_id.state if ok.current_stay_id else "out", "out",
                         "loading ends the parking stay")
        self.assertEqual(vanning.state, "loading")
        self.assertEqual(booking.state, "vanning")
        # a failed inspection is a warning only
        failed.with_context(ufi_vanning_id=vanning.id).action_vanning_load()
        self.assertTrue(failed.loaded)
        self.assertIn("inspection failed", vanning.message_ids[0].body)
        # unload puts the car back in the yard
        failed.action_vanning_unload()
        self.assertFalse(failed.loaded)
        self.assertEqual(failed.current_stay_id.state, "in")
        # limit per container
        box.max_cars = 1
        with self.assertRaises(UserError):
            failed.with_context(ufi_vanning_id=vanning.id).action_vanning_load()
        with self.assertRaises(UserError):
            vanning.action_seal()  # no container number yet
        vanning.container_number = _iso("MSCU", "100387")
        vanning.seal_number = "SEAL-9"
        vanning.action_seal()
        self.assertEqual(vanning.state, "done")
        self.assertTrue(box.sealed_date)
        self.assertEqual(box.process_stage, "sealed")
        self.assertEqual(booking.state, "closed", "the only container is sealed: the loading is closed")
        self.assertEqual(ok.state, "vanned")

    def test_trip_board_suggests_and_plans_combined_trip(self):
        booking, box, vanning, car = self._sealed_booking()
        other = self._booking(carrier_reference="JAAF-456")
        empty = other.container_ids
        board = self.env["ufi.drayage.board"].create({})
        board._suggest()
        self.assertIn(box, board.loaded_ids)
        self.assertIn(empty, board.empty_ids)
        # no port of loading set: no pair (the port must match)
        self.assertFalse(board.pair_loaded_id)
        pol = self.env["ufi.port"].create({"name": "Yokohama", "code": "TSTYK2"})
        (booking | other).write({"pol_id": pol.id})
        board._suggest()
        self.assertEqual(board.pair_loaded_id, box)
        self.assertEqual(board.pair_empty_id, empty)
        action = board.action_plan_pair()
        trip = self.env["ufi.trip"].browse(action["res_id"])
        self.assertEqual(trip.drayage_pattern, "combined")
        self.assertEqual(trip.leg_ids.mapped("container_id"), box | empty)
        trip.driver_id = self.driver
        trip.action_plan()
        board = self.env["ufi.drayage.board"].create({})
        self.assertNotIn(box, board.loaded_ids, "it has a truck now")
        self.assertNotIn(empty, board.empty_ids)
        trip.action_done()
        self.assertTrue(box.returned_date)
        self.assertEqual(box.process_stage, "at_port")
        self.assertTrue(empty.empty_in_date)
        self.assertEqual(empty.vanning_id.state, "waiting", "the empty arrived: Vanning lists it")

    def test_ignore_pair_and_cutoff_window(self):
        booking, box, vanning, car = self._sealed_booking()
        other = self._booking(carrier_reference="JAAF-457")
        pol = self.env["ufi.port"].create({"name": "Kobe", "code": "TSTKOB"})
        (booking | other).write({"pol_id": pol.id})
        booking.cy_open_date = fields.Datetime.now() + timedelta(days=2)
        board = self.env["ufi.drayage.board"].create({})
        board._suggest()
        self.assertFalse(board.pair_loaded_id, "before the CY Open Date: no pair")
        booking.cy_open_date = False
        board._suggest()
        self.assertEqual(board.pair_loaded_id, box)
        board.action_ignore_pair()
        self.assertFalse(board.pair_loaded_id)

    def test_container_number_check(self):
        good = _iso("MSCU", "123456")
        self.assertEqual(container_number_problem(good), "")
        self.assertIn("4 letters", container_number_problem("ABC123"))
        bad = good[:-1] + str((int(good[-1]) + 1) % 10)
        self.assertIn("last digit", container_number_problem(bad))
        booking = self._booking()
        other = self._booking(carrier_reference="X-2")
        booking.container_ids.container_number = good
        other.container_ids.container_number = good
        self.assertIn("duplicate", other.container_ids.number_problem)

    def test_faults_go_to_repair_and_history(self):
        car = self._car(self.cust_a, "GP5-3012345")
        self.assertEqual(car.condition, "not_inspected")
        ins = self.env["ufi.inspection"].create({
            "vehicle_id": car.id, "inspection_company_id": self.eaa.id,
            "fault_ids": [(0, 0, {"name": "Rear brake worn"}), (0, 0, {"name": "Rust under the floor"})]})
        ins.action_set_failed()
        self.assertEqual(car.condition, "failed")
        action = car.action_parking_send_to_repair()
        repair = self.env["ufi.repair"].browse(action["res_id"])
        self.assertEqual(repair.fault_ids, ins.fault_ids, "the repair lists the same faults")
        self.assertIn("Rear brake worn", repair.name)
        self.assertEqual(car.condition, "in_repair")
        repair.fault_ids[0].fixed = True
        car.action_parking_finish_repair()
        self.assertEqual(repair.state, "done")
        self.assertEqual(car.condition, "failed", "still failed until inspected again")
        again = self.env["ufi.inspection"].browse(car.action_parking_reinspect()["res_id"])
        again.action_set_passed()
        self.assertEqual(car.condition, "passed")
        self.assertIn("Inspection 1", car.history_html)
        self.assertIn("Inspection 2", car.history_html)
        self.assertIn("Repair", car.history_html)

    def test_positions_only_unique_when_set(self):
        self._car(self.cust_a, "POS-1")
        self._car(self.cust_b, "POS-2")  # both on A-1: areas, allowed by default
        self.env.company.ufi_unique_positions = True
        with self.assertRaises(ValidationError):
            self._car(self.cust_c, "POS-3")
        board = self.env["ufi.yard.board"].create({})
        self.assertEqual(len(board.stay_ids), 2)
        self.assertIn("A", board.positions_html)

    def test_record_sailing_closes_loading(self):
        booking = self._booking(container_count=2)
        first, second = booking.container_ids
        first.action_empty_arrived()
        car = self._car(self.cust_a, "SAIL-1")
        car.with_context(ufi_vanning_id=first.vanning_id.id).action_vanning_load()
        with self.assertRaises(UserError):
            booking.action_record_sailing()  # still loading
        first.vanning_id.write({"container_number": _iso("MSCU", "555555"), "seal_number": "S1"})
        first.vanning_id.action_seal()
        self.assertEqual(booking.state, "vanning", "the second container is not used yet")
        booking.action_record_sailing()
        self.assertEqual(booking.state, "shipped")
        self.assertTrue(booking.sailed_date)

    def test_invoice_view_lists_missing_prices(self):
        booking, box, vanning, car = self._sealed_booking(chassis="INV-1")
        self.assertEqual(booking.price_missing, self.cust_a.name)
        self.assertEqual(booking.money_state, "to_invoice")
        self.assertIn("Price missing", booking.customers_html)
        with self.assertRaises(UserError):
            booking.action_done()
        booking.customer_line_ids = [(0, 0, {"partner_id": self.cust_a.id, "mode": "per_car", "freight_price": 90000})]
        self.assertFalse(booking.price_missing)
        self.assertTrue(booking.shipping_lines_pending)
        booking.action_create_shipping_lines()
        freight = booking.charge_ids.filtered(lambda c: c.service_type == "freight")
        self.assertEqual(freight.amount, 90000)

    def test_container_service_fee_merges_same_account_lines(self):
        Product = self.env["product.product"]
        vanning = Product.search([("ufi_service_type", "=", "vanning")], limit=1)
        drayage = Product.search([("ufi_service_type", "=", "drayage")], limit=1)
        income = self.company_data["default_account_revenue"]
        (vanning | drayage).product_tmpl_id.with_company(self.env.company).write(
            {"property_account_income_id": income.id, "taxes_id": [(5, 0, 0)]})
        car = self._car(self.cust_a, "FEE-1")
        Charge = self.env["ufi.charge"]
        charges = Charge._create_for("vanning", self.cust_a, 40000, vehicle=car) \
            | Charge._create_for("drayage", self.cust_a, 40000, vehicle=car)
        self.env.company.ufi_service_fee_product_ids = [(6, 0, (vanning | drayage).ids)]
        charges.action_create_invoices()
        move = charges.invoice_id
        self.assertEqual(len(move), 1)
        lines = move.invoice_line_ids.filtered(lambda l: l.display_type == "product")
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines.name, "Container Service Fee")
        self.assertEqual(lines.price_subtotal, 80000)
        self.assertEqual(set(charges.mapped("amount")), {40000}, "the amounts stay separate for reports")
        self.assertEqual(charges.invoice_line_id, lines)

    def test_booking_shown_by_line_booking_number(self):
        booking = self._booking(carrier_reference=False, cutoff=False)
        self.assertEqual(booking.display_name, booking.name, "no line number yet: our own number is shown")
        booking.carrier_reference = "MAEU7788123"
        self.assertEqual(booking.display_name, "MAEU7788123")
        self.assertIn(booking, self.env["ufi.booking"].search([("display_name", "ilike", "7788123")]))
        self.assertIn(booking, self.env["ufi.booking"].search([("display_name", "ilike", booking.name)]))
        with self.assertRaises(ValidationError):
            self._booking(carrier_reference="maeu7788123")
        other = self.env["res.partner"].create({"name": "Other line", "ufi_is_carrier": True})
        self.assertTrue(self._booking(carrier_id=other.id, carrier_reference="MAEU7788123"),
                        "the same number at another shipping line is allowed")

    def test_container_number_asked_at_pickup(self):
        """The line gives only the booking number; Drayage types each container number when it collects the empties."""
        vendor = self.env["res.partner"].create({"name": "Haulier", "ufi_is_transport_vendor": True})
        booking = self._booking(container_count=2)
        one, two = booking.container_ids
        self.assertEqual(one.number_status, "Number comes at pickup")
        self.assertIn("number comes at pickup", booking.process_containers_html)
        trip = self.env["ufi.trip"].create({
            "trip_type": "drayage", "booking_id": booking.id, "operator": "vendor", "vendor_id": vendor.id,
            "leg_ids": [fields.Command.create({"leg_type": "1_empty", "container_id": one.id}),
                        fields.Command.create({"leg_type": "1_empty", "container_id": two.id})]})
        trip.action_plan()
        action = trip.action_record_pickup()
        self.assertEqual(action["res_model"], "ufi.trip.pickup")
        wizard = self.env["ufi.trip.pickup"].browse(action["res_id"])
        self.assertEqual(len(wizard.line_ids), 2, "one number per empty container")
        with self.assertRaises(UserError):
            wizard.action_confirm()  # numbers missing
        first, second = wizard.line_ids
        good = _iso("MSCU", "500100")
        first.container_number = good
        second.container_number = good[:-1] + str((int(good[-1]) + 1) % 10)
        self.assertEqual(first.problem, "Format is correct")
        self.assertNotEqual(second.problem, "Format is correct")
        with self.assertRaises(UserError):
            wizard.action_confirm()  # wrong check digit, not accepted
        second.container_number = _iso("TGHU", "700200")
        wizard.action_confirm()
        self.assertEqual(trip.state, "picked_up")
        self.assertEqual(one.container_number, _iso("MSCU", "500100"))
        self.assertEqual(two.container_number, _iso("TGHU", "700200"))
        self.assertIn(_iso("TGHU", "700200"), booking.container_number or "")
        self.assertFalse(one.empty_in_date, "picked up is not yet arrived at the yard")
        # numbers known: Picked up needs no window on the next trip
        trip2 = self.env["ufi.trip"].create({
            "trip_type": "drayage", "booking_id": booking.id, "operator": "vendor", "vendor_id": vendor.id,
            "leg_ids": [fields.Command.create({"leg_type": "2_loaded", "container_id": one.id})]})
        trip2.action_plan()
        trip2.action_record_pickup()
        self.assertEqual(trip2.state, "picked_up")

    def test_pickup_correction_and_closed_containers(self):
        vendor = self.env["res.partner"].create({"name": "Haulier 2", "ufi_is_transport_vendor": True})
        first = self._booking(carrier_reference="FIX-1")
        good = _iso("MSCU", "600300")
        first.container_ids.container_number = good
        booking = self._booking(carrier_reference="FIX-2")
        box = booking.container_ids
        trip = self.env["ufi.trip"].create({
            "trip_type": "drayage", "booking_id": booking.id, "operator": "vendor", "vendor_id": vendor.id,
            "leg_ids": [fields.Command.create({"leg_type": "1_empty", "container_id": box.id})]})
        trip.action_plan()
        wizard = self.env["ufi.trip.pickup"].browse(trip.action_record_pickup()["res_id"])
        wizard.line_ids.write({"container_number": good, "accept": True})
        with self.assertRaises(UserError):
            wizard.action_confirm()  # already on FIX-1: "Number is right" does not override that
        typo = _iso("TGHU", "800400")
        wizard.line_ids.container_number = typo
        wizard.action_confirm()
        # correct the typo: recorded in the booking history
        right = _iso("TGHU", "800401")
        fix = self.env["ufi.container.renumber"].with_context(
            **box.action_open_renumber()["context"]).create({"new_number": right, "reason": "typed wrong"})
        fix.action_confirm()
        self.assertEqual(box.container_number, right)
        self.assertEqual(trip.leg_ids.container_number, right)
        self.assertIn("typed wrong", booking.message_ids[0].body)
        fix2 = self.env["ufi.container.renumber"].create(
            {"booking_id": booking.id, "container_id": box.id, "new_number": good, "reason": "x"})
        with self.assertRaises(UserError):
            fix2.action_confirm()  # number of another live booking
        # a sailed booking's container gets no new truck move
        booking.state = "shipped"
        with self.assertRaises(UserError):
            self.env["ufi.trip"].create({
                "trip_type": "drayage", "booking_id": booking.id, "operator": "vendor", "vendor_id": vendor.id,
                "leg_ids": [fields.Command.create({"leg_type": "2_loaded", "container_id": box.id})]})
