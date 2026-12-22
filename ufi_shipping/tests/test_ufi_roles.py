from datetime import timedelta

from lxml import etree

from odoo import fields
from odoo.exceptions import AccessError
from odoo.fields import Command
from odoo.tests import new_test_user, tagged

from .test_ufi_flow import UfiCommon


@tagged("post_install", "-at_install")
class TestUfiRoles(UfiCommon):
    """One shipment, where every press is made by the person whose job it is, with only that person's rights."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # new users would get the all-in-one operator role, so it is taken out of the defaults here
        default = cls.env.ref("base.default_user_group", raise_if_not_found=False)
        if default:
            default.implied_ids -= cls.env.ref("ufi_shipping.group_ufi_operator")
        for role in ("sales", "operations", "yard", "accounts", "management", "driver"):
            user = new_test_user(cls.env, f"ufi_{role}", groups=f"base.group_user,ufi_shipping.group_ufi_{role}")
            setattr(cls, f"u_{role}", user)
        cls.driver.user_id = cls.u_driver

    def _read_form(self, record, user):
        """Read every field of the form the way the screen does."""
        record = record.with_user(user)
        self.env.invalidate_all()
        arch = etree.fromstring(record.get_view(view_type="form")["arch"])
        relational = ("many2one", "one2many", "many2many")
        spec = {}
        for node in arch.xpath("//field[not(ancestor::field)]"):
            name = node.get("name")
            field = record._fields[name]
            spec[name] = {}
            if field.type in relational:
                sub = {"display_name": {}}
                if field.type != "many2one":
                    for column in node.xpath("./list/field"):
                        other = self.env[field.comodel_name]._fields[column.get("name")]
                        sub[column.get("name")] = {"fields": {"display_name": {}}} if other.type in relational else {}
                spec[name] = {"fields": sub}
        return record.web_read(spec)

    def test_shipment_by_roles(self):
        env = self.env
        # sales registers the car
        car = env["ufi.vehicle"].with_user(self.u_sales).create({
            "chassis_number": "ROLE-1", "partner_id": self.cust_a.id, "model_id": self.model.id, "make_id": self.make.id,
            "destination_port_id": self.port.id, "export_papers_ready": True})
        # the yard checks it in and records the inspection
        wizard = env["ufi.yard.checkin"].with_user(self.u_yard).create({"chassis_number": "ROLE-1", "yard_id": self.yard.id})
        wizard.action_check_in()
        self.assertEqual(car.state, "in_yard")
        inspection = env["ufi.inspection"].with_user(self.u_yard).create({
            "vehicle_id": car.id, "inspection_company_id": self.eaa.id, "vendor_fee": 3000, "customer_price": 5000})
        inspection.action_set_passed()
        # operations books, loads, closes
        booking = env["ufi.booking"].with_user(self.u_operations).create({
            "carrier_id": self.carrier.id, "carrier_reference": "ROLE-REF", "pod_id": self.port.id, "max_cars": 2,
            "carrier_cost": 100000, "container_size": "40", "cutoff": fields.Datetime.now() + timedelta(days=7)})
        booking.action_confirm()
        self._read_form(booking, self.u_operations)
        booking.action_guide_empty_arrived()
        trip = booking.drayage_trip_ids
        trip.driver_id = self.driver
        add = env["ufi.booking.add.cars"].with_user(self.u_operations).create({
            "booking_id": booking.id, "vehicle_ids": [Command.set(car.ids)], "freight_price": 150000})
        add.action_add()
        env["ufi.vanning.scan"].with_user(self.u_operations).create(
            {"booking_id": booking.id, "chassis_number": "ROLE-1"}).action_scan()
        booking.write({"container_number": "ROLE0000001", "seal_number": "S1"})
        # accounts records the carrier bill
        booking.with_user(self.u_accounts).action_guide_record_carrier_bill()
        bill = booking.sudo()._guide_bill()
        self.assertEqual(bill.state, "posted")
        booking.action_close_vanning()
        self.assertEqual(booking.state, "closed")
        # the driver takes it to the port
        leg = trip.leg_ids.filtered(lambda l: l.leg_type == "2_loaded").with_user(self.u_driver)
        trip.action_plan()
        self._read_form(trip, self.u_driver)
        leg.write({"seal_number": "S1", "gate_place": "Daikoku"})
        leg.action_receipt_done()
        self.assertEqual(trip.state, "done")
        # operations: B/L and sailing
        booking.bl_number = "ROLE-MBL"
        booking.action_guide_issue_bl()
        master, house = booking.bl_ids, booking.vehicle_ids.house_bl_id
        self.assertTrue(master and house)
        self._read_form(master, self.u_operations)
        self._read_form(house, self.u_operations)
        booking.action_sail()
        # accounts: invoice, payment, release, close
        acc = booking.with_user(self.u_accounts)
        self._read_form(booking, self.u_accounts)
        acc.action_guide_invoice_confirm()
        invoice = booking.sudo().charge_ids.invoice_id
        self.assertEqual(invoice.state, "posted")
        env["account.payment.register"].with_user(self.u_accounts).with_context(
            active_model="account.move", active_ids=invoice.ids).create({})._create_payments()
        self.env.invalidate_all()
        self.assertTrue(house.paid)
        booking.action_release_bl()
        self.assertEqual(house.state, "released")
        acc.action_done()
        self.assertEqual(booking.state, "done")
        # everybody who can reach a screen can read it; management cannot change anything
        for record in (booking, car, trip, master, house, inspection):
            for user in (self.u_operations, self.u_accounts, self.u_management):
                self._read_form(record, user)
        for user in (self.u_sales, self.u_yard, self.u_driver):
            self._read_form(booking, user)
            self._read_form(car, user)
        with self.assertRaises(AccessError):
            booking.with_user(self.u_management).write({"carrier_reference": "X"})

    def test_home_by_role(self):
        self._car(self.cust_a, "ROLE-2")
        Home = self.env["ufi.home"]
        driver = Home.with_user(self.u_driver).get_menu()
        self.assertFalse(driver["steps"])
        self.assertFalse(driver["todo"])
        self.env["ufi.trip"].create({"trip_type": "truck", "driver_id": self.driver.id, "state": "planned"})
        self.assertEqual([t["count"] for t in Home.with_user(self.u_driver).get_menu()["todo"]], [1])
        for user in (self.u_sales, self.u_operations, self.u_yard, self.u_accounts, self.u_management):
            self.assertTrue(Home.with_user(user).get_menu()["areas"])
