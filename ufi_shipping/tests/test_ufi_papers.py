from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from ..models.car_names import container_number_problem, guess_fuel, known_model


@tagged("post_install", "-at_install")
class TestUfiPapers(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids = [Command.link(cls.env.ref("ufi_shipping.group_ufi_admin").id)]
        cls.env["ufi.yard"].search([]).active = False
        cls.yard = cls.env["ufi.yard"].create({"name": "Paste yard"})
        cls.country = cls.env["res.country"].create({"name": "Pasteland", "code": "X1"})
        cls.port = cls.env["ufi.port"].create({"name": "Paste port", "code": "PSTPT", "country_id": cls.country.id})
        cls.line = cls.env["res.partner"].create({"name": "Paste line", "ufi_is_carrier": True})
        cls.customer = cls.env["res.partner"].create({"name": "Example Trading"})

    def _paste(self, text, **vals):
        wizard = self.env["ufi.car.paste"].create(dict(vals, text=text, yard_id=self.yard.id))
        wizard.action_read()
        return wizard

    def test_names_and_numbers(self):
        self.assertFalse(container_number_problem("UFIU 123456 0"))
        self.assertIn("mistyped", container_number_problem("UFIU1234561"))
        self.assertIn("4 letters", container_number_problem("UFI1234560"))
        self.assertEqual(known_model("HINO RANGER"), ("Hino", "Ranger"))
        self.assertEqual(known_model("ADVAN"), ("Nissan", "AD Van"))
        self.assertEqual(guess_fuel("GP5-1000001"), "hybrid")
        self.assertEqual(guess_fuel("KDH201-0000001"), "normal")

    def test_paste_excel_list(self):
        """The customer's Excel rows: new cars with consignee, port from the country, yard and expected cars."""
        head = ["SR NO", "Car Name", "CHASSIS NUMBER", "YEAR", "Arrival Date", "DESTINATION", "Inspection Status",
                "MASSHOU", "Company", "Current Location", "Consignee"]
        today = fields.Date.context_today(self.env.user)
        arrival = today.strftime("%d-%m")
        rows = [head,
                ["1", "HIACE", "KDH200-9000001", "", "", "Pasteland", "Not requied", "No", "Example Trading", "IN Yard",
                 "BUYER   MOTORS   CC"],
                ["2", "HINO RANGER", "FD3HLA-90002", "2015", "", "Pasteland", "Not requied", "Yes", "Example Trading",
                 "IN Yard", ""],
                ["3", "FIT", "GP5-9000003", "", arrival, "Pasteland", "", "No", "Example Trading", "", ""],
                ["4", "MYSTERY", "ZZ1-9000004", "", "", "Pasteland", "", "No", "Nobody Known", "", ""]]
        wizard = self._paste("EXAMPLE TRADING\n" + "\n".join("\t".join(r) for r in rows))
        self.assertEqual(wizard.line_ids.mapped("chassis_number"),
                         ["KDH200-9000001", "FD3HLA-90002", "GP5-9000003", "ZZ1-9000004"])
        self.assertEqual(wizard.problem_count, 1)
        with self.assertRaises(UserError):
            wizard.action_save()
        wizard.line_ids[3].skip = True
        wizard.action_save()
        cars = wizard.line_ids[:3].vehicle_id
        hiace, ranger, fit = cars
        self.assertEqual(cars.partner_id, self.customer)
        self.assertEqual(cars.destination_port_id, self.port)
        self.assertEqual((hiace.model_id.name, ranger.make_id.name, ranger.year), ("Hiace", "Hino", 2015))
        self.assertEqual(hiace.consignee_id.name, "BUYER MOTORS CC")
        self.assertFalse(hiace.inspection_needed)
        self.assertEqual((hiace.state, ranger.state, fit.state), ("in_yard", "ready", "new"))
        self.assertEqual((fit.yard_stay_ids.state, fit.yard_stay_ids.expected_date), ("expected", today))
        self.assertEqual(fit.fuel_type, "hybrid")
        # the same list again only updates: nothing is made twice
        again = self._paste("\n".join("\t".join(r) for r in rows[:4]))
        self.assertEqual(set(again.line_ids.mapped("status")), {"known"})
        again.action_save()
        self.assertEqual(self.env["ufi.vehicle"].search_count([("chassis_number", "in", cars.mapped("chassis_number"))]), 3)

    def test_paste_loading_list_to_receipts(self):
        """The yard's WhatsApp message loads the containers; then loading list, hybrid paper and port receipts."""
        booking = self.env["ufi.booking"].create({"carrier_id": self.line.id, "carrier_reference": "PASTE-1",
                                                  "pod_id": self.port.id, "container_count": 2, "cutoff": fields.Datetime.now() + timedelta(days=7)})
        text = ("Container Number 1\nContainer Number: UFIU1234560\nSeal: ML-1\nTotal Vehicle Loaded 2\n"
                "Harrier Chassis: ACU30-9000001\nLand Cruiser Chassis: TRJ250-9000002\n"
                "Container Number 2\nContainer Number:UFIU2208713\nTotal Vehicle Loaded 3\n"
                "Fit Chassis: GP5-9000003\nX-Trail Chassis: NT31-900004")
        wizard = self._paste(text, booking_id=booking.id, partner_id=self.customer.id)
        self.assertIn("says 3 cars, but 2", wizard.warning)
        self.assertEqual(wizard.line_ids.mapped("container_number"), ["UFIU1234560"] * 2 + ["UFIU2208713"] * 2)
        with self.assertRaises(UserError):
            wizard.action_save()  # the customer is new on the booking: a price is needed
        wizard.freight_price = 90000
        wizard.action_save()
        box1, box2 = booking.container_ids
        self.assertEqual((box1.container_number, box1.seal_number, box1.loaded_count), ("UFIU1234560", "ML-1", 2))
        self.assertEqual((box2.container_number, box2.loaded_count, booking.state), ("UFIU2208713", 2, "vanning"))
        self.assertIn("Total Vehicle Loaded 2\nHarrier Chassis: ACU30-9000001", booking.loading_text)
        self.assertIn("GP5-9000003 (Hybrid)", booking.loading_text)
        page = self.env["ir.actions.report"]._render_qweb_html("ufi_shipping.report_loading_list", booking.ids)[0].decode()
        self.assertIn("UFIU2208713", page)
        self.assertIn("wa.me", booking.action_whatsapp_loading_list()["url"])
        # hybrid: asked for until it is sent
        self.assertEqual(booking.hybrid_count, 1)
        todo = {t["key"] for t in self.env["ufi.home"]._todo()}
        self.assertIn("Hybrid cars: declaration to send", todo)
        booking.action_hybrid_papers_sent()
        # receipts: gate out of the empty, gate in of the loaded container
        booking.action_create_drayage()
        leg = box2.leg_ids.filtered(lambda l: l.leg_type == "1_empty")
        day = fields.Datetime.to_datetime("2026-01-10 03:00:00")
        leg.write({"gate_time": day, "weight_kg": 3810, "container_number": "UFIU2208713"})
        leg.action_receipt_done()
        self.assertEqual((leg.state, box2.empty_in_date), ("done", fields.Date.to_date("2026-01-10")))
        leg.container_number = "UFIU1234560"
        self.assertIn("UFIU2208713", leg.receipt_problem)
        loaded = box2.leg_ids.filtered(lambda l: l.leg_type == "2_loaded")
        loaded.write({"seal_number": "ML-2", "weight_kg": 9430, "terminal_slot": "3A0102"})
        self.assertEqual((box2.seal_number, box2.gross_weight, box2.terminal_slot), ("ML-2", 9430, "3A0102"))
        booking.container_number = booking.container_number
        # one customer, two consignees: two B/Ls
        booking.vehicle_ids[0].consignee_id = self.env["res.partner"].create({"name": "Other buyer"})
        booking.action_close_vanning()
        booking.bl_number = "PASTE-BL"
        booking.action_guide_issue_bl()
        self.assertEqual(len(booking.house_bl_ids), 2)
        self.assertEqual(set(booking.house_bl_ids.consignee_id.mapped("name")), {"Other buyer", self.customer.name})

    def test_open_screens(self):
        """The paste screen opens empty, and staff may add a customer (both failed in the browser once)."""
        wizard = self.env["ufi.car.paste"]
        spec = {"step": {}, "summary": {}, "new_customer_names": {}, "problem_count": {}}
        self.assertEqual(wizard.onchange({}, [], spec)["value"]["step"], "paste")
        for group in ("sales", "operations", "accounts"):
            user = self.env["res.users"].create({
                "name": group, "login": f"screen_{group}", "group_ids": [(6, 0, [self.env.ref(f"ufi_shipping.group_ufi_{group}").id])]})
            self.assertTrue(self.env["res.partner"].with_user(user).has_access("create"), group)
