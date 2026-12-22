from datetime import timedelta

from dateutil.relativedelta import relativedelta
from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.ufi_shipping.hooks import post_init_hook


@tagged("post_install", "-at_install")
class TestUfiUi(AccountTestInvoicingCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids = [Command.link(cls.env.ref("ufi_shipping.group_ufi_admin").id)]

    def test_every_screen_opens(self):
        """Every UFI window action loads its views and reads its records without error."""
        data = self.env["ir.model.data"].search([("module", "=", "ufi_shipping"),
                                                  ("model", "=", "ir.actions.act_window")])
        actions = self.env["ir.actions.act_window"].browse(data.mapped("res_id"))
        self.assertGreater(len(actions), 30)
        for action in actions:
            Model = self.env[action.res_model]
            modes = [m for m in action.view_mode.split(",") if m != "activity" or "activity_ids" in Model._fields]
            Model.get_views([(False, m) for m in modes])
            if not Model._transient:
                Model.web_search_read([], {"display_name": {}}, limit=5)

    def test_wip_report_action(self):
        self.env.company.ufi_wip_account_id = self.company_data["default_account_assets"]
        action = self.env["ufi.booking"].action_open_wip_report()
        self.assertEqual(action["res_model"], "account.move.line")

    def test_menus_by_role(self):
        app = self.env.ref("ufi_shipping.menu_ufi_root")
        self.assertFalse(app.parent_id, "UFI Shipping is one main app")
        home = self.env.ref("ufi_shipping.menu_ufi_home")
        self.assertEqual(app.action, home.action, "The app opens on the main menu cards")
        roots = app.child_id - home
        self.assertEqual(len(roots), 9, "Five processes, contacts, reports, configuration, plus My trips for drivers")
        leaves = self.env["ir.ui.menu"].search([("id", "child_of", app.id), ("id", "not in", (app | home).ids)])
        actions = [m.action for m in leaves if m.action]
        self.assertEqual(len(actions), len(set(actions)), "Every screen is in one place only")

        def visible_roots(group_xmlid):
            user = self.env["res.users"].create({
                "name": group_xmlid, "login": group_xmlid,
                "group_ids": [Command.set([self.env.ref(group_xmlid).id])],
                "company_id": self.env.company.id, "company_ids": [Command.set(self.env.company.ids)]})
            visible = self.env["ir.ui.menu"].with_user(user)._visible_menu_ids()
            return set(roots.filtered(lambda m: m.id in visible).mapped("name"))

        self.assertEqual(visible_roots("ufi_shipping.group_ufi_yard"), {"Parking", "Vanning"})
        self.assertEqual(visible_roots("ufi_shipping.group_ufi_driver"), {"My trips"})
        self.assertEqual(visible_roots("ufi_shipping.group_ufi_accounts"), {"Invoice & B/L", "Contacts", "Reports"})
        self.assertEqual(visible_roots("ufi_shipping.group_ufi_operations"),
                         {"Booking", "Drayage", "Parking", "Vanning", "Invoice & B/L", "Reports"})
        self.assertEqual(visible_roots("ufi_shipping.group_ufi_sales"), {"Booking", "Parking", "Contacts", "Reports"})
        self.assertEqual(visible_roots("ufi_shipping.group_ufi_admin"), {
            "Booking", "Drayage", "Parking", "Vanning", "Invoice & B/L", "Contacts", "Reports", "Configuration"})
        self.assertEqual(len(visible_roots("ufi_shipping.group_ufi_management")), 7)

    def test_install_hook_sets_accounts_and_tax(self):
        Account = self.env["account.account"]

        def account(code, name, account_type):
            found = Account.search([("code", "=", code), *Account._check_company_domain(self.env.company)], limit=1)
            return found or Account.create({"name": name, "code": code, "account_type": account_type})

        income = account("400001", "Freight income", "income")
        cost = account("500001", "Freight cost", "expense_direct_cost")
        transport_income = account("400003", "Transport income", "income")
        self.company_data["default_tax_sale"].amount = 10
        post_init_hook(self.env(su=True))
        company = self.env.company
        freight = self.env.ref("ufi_shipping.product_ocean_freight_40").product_tmpl_id.with_company(company)
        transport = self.env.ref("ufi_shipping.product_transport").product_tmpl_id.with_company(company)
        self.assertEqual(freight.property_account_income_id, income)
        self.assertEqual(freight.property_account_expense_id, cost)
        self.assertFalse(freight.taxes_id.filtered(lambda t: t.company_id == company))
        self.assertEqual(transport.property_account_income_id, transport_income)
        self.assertIn(self.company_data["default_tax_sale"], transport.taxes_id)

    def test_dashboard_data(self):
        """The dashboard loads for an admin and for a yard user, each seeing only what the role may read."""
        data = self.env["ufi.dashboard"].get_data()
        keys = {t["key"] for t in data["tiles"]}
        self.assertTrue({"yard", "ready", "free", "cutoff", "trips", "charges"} <= keys)
        self.assertEqual(len(data["journey"]), 9)
        self.assertEqual(len(data["profit"]), 6)
        yard_user = self.env["res.users"].create({
            "name": "Yard", "login": "yard_dash",
            "group_ids": [Command.set([self.env.ref("ufi_shipping.group_ufi_yard").id])],
            "company_id": self.env.company.id, "company_ids": [Command.set(self.env.company.ids)]})
        data = self.env["ufi.dashboard"].with_user(yard_user).get_data()
        self.assertNotIn("charges", {t["key"] for t in data["tiles"]})

    def test_main_menu_cards_by_role(self):
        """The main menu shows one card per area the role can open, with counts of waiting work."""
        data = self.env["ufi.home"].get_menu()
        names = [a["name"] for a in data["areas"]]
        self.assertEqual([n for n in names if n != "My trips"], [
            "Booking", "Drayage", "Parking", "Vanning", "Invoice & B/L", "Contacts", "Reports", "Configuration"])
        parking = next(a for a in data["areas"] if a["name"] == "Parking")
        insp = next(i for i in parking["items"] if i["name"].endswith("Inspections"))
        self.assertIsInstance(insp["count"], int)
        self.assertTrue(all(i["action_id"] for a in data["areas"] for i in a["items"]))
        driver = self.env["res.users"].create({
            "name": "Driver", "login": "driver_home",
            "group_ids": [Command.set([self.env.ref("ufi_shipping.group_ufi_driver").id])],
            "company_id": self.env.company.id, "company_ids": [Command.set(self.env.company.ids)]})
        data = self.env["ufi.home"].with_user(driver).get_menu()
        self.assertEqual([a["name"] for a in data["areas"]], ["My trips"])
        self.assertEqual([i["name"] for i in data["areas"][0]["items"]], ["My trips"])

    def test_reinspection_after_failure(self):
        """Failed -> repair -> re-inspection (own price) -> passed clears the flag; history is kept."""
        partner = self.env["res.partner"].create({"name": "Cust R"})
        inspector = self.env["res.partner"].create({"name": "Insp R", "ufi_is_inspection_company": True})
        make = self.env["ufi.car.make"].create({"name": "Make R"})
        model = self.env["ufi.car.model"].create({"name": "Model R", "make_id": make.id})
        car = self.env["ufi.vehicle"].create({"chassis_number": "REINSP-1", "partner_id": partner.id,
                                              "make_id": make.id, "model_id": model.id})
        first = self.env["ufi.inspection"].create({"vehicle_id": car.id, "inspection_company_id": inspector.id,
                                                   "vendor_fee": 6000, "customer_price": 9000})
        first.action_set_failed()
        self.assertTrue(car.inspection_failed)
        self.assertEqual(first.follow_up, "repair")
        self.assertEqual(car.inspection_follow_up, "repair")
        with self.assertRaises(UserError):
            self.env["ufi.inspection"].create({"vehicle_id": car.id, "inspection_company_id": inspector.id}
                                              ).action_reinspect()
        repair = self.env["ufi.repair"].browse(car.action_ui_send_to_repair()["res_id"])
        self.assertEqual(repair.inspection_id, first)
        self.assertEqual(first.follow_up, "repairing")
        repair.action_done()
        self.assertTrue(repair.reinspection_due)
        self.assertEqual(first.follow_up, "reinspect")
        self.env.company.write({"ufi_reinspection_fee_set": True, "ufi_reinspection_fee": 3000,
                                "ufi_reinspection_price": 4500})
        second = self.env["ufi.inspection"].browse(repair.action_reinspect()["res_id"])
        self.assertEqual((second.previous_id, second.attempt, second.customer_price), (first, 2, 4500))
        self.assertEqual(first.follow_up, "booked")
        self.assertEqual(first.action_reinspect()["res_id"], second.id, "Booking twice opens the same one")
        self.assertTrue(car.inspection_failed, "Still failed until the re-inspection passes")
        second.action_set_passed()
        self.assertFalse(car.inspection_failed)
        self.assertEqual(car.inspection_result, "passed")
        self.assertEqual(len(car.inspection_ids), 2)
        self.assertIn("Re-inspection", second.charge_id.name)
        self.assertEqual(second.charge_id.amount, 4500)
        self.assertEqual(first.charge_id.amount, 9000)

    def test_rundown_fixes(self):
        """Issues found in the full run-down: roles can open their lists, pickups expect the car at the
        yard, Add cars offers the waiting cars, staff land on the UFI main menu."""
        def user(group, login):
            return self.env["res.users"].create({
                "name": login, "login": login, "group_ids": [Command.set([self.env.ref(group).id])],
                "company_id": self.env.company.id, "company_ids": [Command.set(self.env.company.ids)]})
        yard = user("ufi_shipping.group_ufi_yard", "rd_yard")
        self.assertEqual(yard.action_id.id, self.env.ref("ufi_shipping.action_ufi_home").id)
        spec = {"vendor_billed": {}, "invoiced": {}, "follow_up": {}, "display_name": {}}
        self.env["ufi.inspection"].with_user(yard).web_search_read([], spec, limit=5)
        accounts = user("ufi_shipping.group_ufi_accounts", "rd_acc")
        self.env["ufi.repair"].with_user(accounts).web_search_read([("vendor_billed", "=", False)],
                                                                   {"vendor_billed": {}}, limit=5)
        # pickup line goes to the yard by default, so the car is expected at the gate
        partner = self.env["res.partner"].create({"name": "RD cust"})
        make = self.env["ufi.car.make"].create({"name": "RD make"})
        model = self.env["ufi.car.model"].create({"name": "RD model", "make_id": make.id})
        port = self.env["ufi.port"].create({"name": "RD port", "code": "RDPRT"})
        self.env["ufi.yard"].create({"name": "RD yard"})
        car = self.env["ufi.vehicle"].create({"chassis_number": "RD-1", "partner_id": partner.id, "make_id": make.id,
                                              "model_id": model.id, "destination_port_id": port.id})
        driver = self.env["ufi.driver"].create({"name": "RD driver"})
        trip = self.env["ufi.trip"].create({"trip_type": "pickup", "driver_id": driver.id,
                                            "line_ids": [Command.create({"vehicle_id": car.id})]})
        self.assertTrue(trip.line_ids.to_yard_id)
        trip.action_plan()
        checkin = self.env["ufi.yard.checkin"].create({"chassis_number": "rd-1"})
        self.assertEqual(checkin.found_status, "expected")
        self.assertEqual(checkin.yard_id, trip.line_ids.to_yard_id)
        checkin.action_check_in()
        self.assertFalse(car.current_stay_id.unexpected)
        # Add cars lists the waiting car with a tick box
        carrier = self.env["res.partner"].create({"name": "RD line", "ufi_is_carrier": True})
        booking = self.env["ufi.booking"].create({"carrier_id": carrier.id, "carrier_reference": "RD", "pod_id": port.id, "cutoff": fields.Datetime.now() + timedelta(days=7)})
        booking.action_confirm()
        wizard = self.env["ufi.booking.add.cars"].with_context(default_booking_id=booking.id).create({"freight_price": 1000})
        line = wizard.line_ids.filtered(lambda l: l.vehicle_id == car)
        self.assertTrue(line)
        line.pick = True
        wizard.action_add()
        self.assertEqual(car.booking_id, booking)
        # B/L: the next step asks for the number before Issue B/L
        booking.write({"state": "closed", "export_papers_done": True})
        self.assertIn("B/L number", booking.next_step)
        booking.bl_number = "RD-BL"
        booking.action_issue_bl()
        self.assertTrue(booking.bl_issued)

    def test_carrier_bill_and_container_receipt(self):
        """Create carrier bill drafts the shipping line's bill to WIP; drayage legs fill the container dates."""
        self.env.company.ufi_wip_account_id = self.company_data["default_account_assets"]
        port = self.env["ufi.port"].create({"name": "CB port", "code": "CBPRT"})
        carrier = self.env["res.partner"].create({"name": "CB line", "ufi_is_carrier": True})
        booking = self.env["ufi.booking"].create({"carrier_id": carrier.id, "carrier_reference": "CB-1",
                                                  "pod_id": port.id, "container_size": "40", "cutoff": fields.Datetime.now() + timedelta(days=7)})
        booking.action_confirm()
        with self.assertRaises(UserError):
            booking.action_create_carrier_bill()
        booking.carrier_cost = 300000
        bill = self.env["account.move"].browse(booking.action_create_carrier_bill()["res_id"])
        self.assertEqual((bill.move_type, bill.state, bill.partner_id), ("in_invoice", "draft", carrier))
        line = bill.invoice_line_ids
        self.assertEqual(line.ufi_booking_id, booking)
        self.assertEqual(line.account_id, self.env.company.ufi_wip_account_id)
        self.assertEqual(line.price_unit, 300000)
        self.assertEqual(booking.carrier_bill_id, bill)
        self.assertEqual(booking.action_create_carrier_bill()["res_id"], bill.id, "A second press opens the same bill")
        # empty container in, loaded container back
        booking.action_create_drayage()
        trip = booking.drayage_trip_ids
        leg1 = trip.leg_ids.filtered(lambda l: l.leg_type == "1_empty")
        leg1.container_number = "MSKU1234567"
        leg1.action_done()
        self.assertEqual(booking.container_out_date, fields.Date.context_today(booking))
        self.assertEqual(booking.container_number, "MSKU1234567")
        leg2 = self.env["ufi.trip.leg"].create({"trip_id": trip.id, "leg_type": "2_loaded"})
        leg2.action_done()
        self.assertEqual(booking.container_return_date, fields.Date.context_today(booking))

    def test_vendor_bill_from_work_done(self):
        """One draft bill per vendor statement: a line per inspection with the car and fee; billed work drops off."""
        partner = self.env["res.partner"].create({"name": "VB cust"})
        inspector = self.env["res.partner"].create({"name": "VB insp", "ufi_is_inspection_company": True})
        make = self.env["ufi.car.make"].create({"name": "VB make"})
        model = self.env["ufi.car.model"].create({"name": "VB model", "make_id": make.id})
        day = fields.Date.today().replace(day=1) - relativedelta(days=3)
        cars = self.env["ufi.vehicle"]
        for chassis in ("VB-1", "VB-2"):
            car = self.env["ufi.vehicle"].create({"chassis_number": chassis, "partner_id": partner.id,
                                                  "make_id": make.id, "model_id": model.id})
            self.env["ufi.inspection"].create({"vehicle_id": car.id, "inspection_company_id": inspector.id,
                                               "date": day, "result": "passed", "vendor_fee": 6000})
            cars |= car
        wizard = self.env["ufi.vendor.bill.wizard"].create({"kind": "inspection", "vendor_id": inspector.id})
        self.assertEqual((wizard.item_count, wizard.total), (2, 12000))
        bill = self.env["account.move"].browse(wizard.action_create()["res_id"])
        self.assertEqual(bill.partner_id, inspector)
        self.assertEqual(set(bill.invoice_line_ids.ufi_vehicle_id.ids), set(cars.ids))
        bill.invoice_date = day
        bill.action_post()
        again = self.env["ufi.vendor.bill.wizard"].create({"kind": "inspection", "vendor_id": inspector.id})
        self.assertEqual(again.item_count, 0)

    def test_one_operator_does_everything(self):
        """A new user gets the all-in-one Operator role: every menu but Settings, every Start button,
        a 'work today' list, and no access errors on any list."""
        op = self.env["res.users"].create({"name": "Op", "login": "op_all",
                                           "company_id": self.env.company.id,
                                           "company_ids": [Command.set(self.env.company.ids)]})
        self.assertTrue(op.has_group("ufi_shipping.group_ufi_operator"), "Operator is the default role")
        roots = self.env.ref("ufi_shipping.menu_ufi_root").child_id
        visible = set(self.env["ir.ui.menu"].with_user(op)._visible_menu_ids())
        names = set(roots.filtered(lambda m: m.id in visible).mapped("name"))
        self.assertEqual(names, set(roots.mapped("name")) - {"Configuration", "My trips"})
        data = self.env["ufi.home"].with_user(op).get_menu()
        labels = {s["label"] for s in data["starts"]}
        self.assertTrue({"Register a new car", "Book a container", "Check a car in at the gate",
                         "Invoice a customer", "Enter a vendor's monthly bill"} <= labels)
        self.assertIsInstance(data["todo"], list)
        data_actions = self.env["ir.model.data"].search([("module", "=", "ufi_shipping"),
                                                         ("model", "=", "ir.actions.act_window")])
        for action in self.env["ir.actions.act_window"].browse(data_actions.mapped("res_id")):
            Model = self.env[action.res_model].with_user(op)
            if not Model._transient and Model.has_access("read"):
                Model.web_search_read([], {"display_name": {}}, limit=3)

    def test_sample_data_load_and_remove(self):
        Sample = self.env["ufi.sample.data"]
        if Sample.is_loaded():
            Sample.unload()
        self.assertTrue(Sample.load())
        self.assertFalse(Sample.load(), "Loading twice does nothing")
        booking = self.env.ref("ufi_sample.bkg_mba")
        self.assertEqual(booking.car_count, 6)
        self.assertEqual(booking.space_status, "filling")
        self.assertTrue(booking.action_ui_cars()["domain"])
        car = self.env.ref("ufi_sample.car_5")
        self.assertTrue(car.inspection_failed)
        self.assertEqual(car.inspection_count, 1)
        self.assertGreater(car.journey_progress, 0)
        partner = self.env.ref("ufi_sample.cust_mombasa")
        self.assertEqual(partner.ufi_booking_count, 2)
        data = self.env["ufi.dashboard"].get_data()
        tiles = {t["key"]: t for t in data["tiles"]}
        self.assertGreaterEqual(tiles["yard"]["value"], 10)
        self.assertTrue(data["bookings"])
        Sample.unload()
        self.assertFalse(Sample.is_loaded())
        self.assertFalse(self.env["ufi.vehicle"].search([("chassis_number", "=", "NT32-512009")]))

    def test_counters_for_every_role(self):
        """Smart-button counters on the car, booking and customer forms never fail for a role
        that cannot read invoices or lines to invoice."""
        Sample = self.env["ufi.sample.data"]
        if Sample.is_loaded():
            Sample.unload()  # demo databases load it in another company
        Sample.load()
        car = self.env.ref("ufi_sample.car_8")
        booking = self.env.ref("ufi_sample.bkg_mba")
        partner = self.env.ref("ufi_sample.cust_mombasa")
        for group in ("sales", "operations", "yard", "accounts", "driver", "management"):
            user = self.env["res.users"].create({
                "name": group, "login": f"ui_{group}",
                "group_ids": [Command.set([self.env.ref(f"ufi_shipping.group_ufi_{group}").id])],
                "company_id": self.env.company.id, "company_ids": [Command.set(self.env.company.ids)]})
            partner.with_user(user).read(["ufi_booking_count", "ufi_charge_count", "ufi_complaint_count"])
            if self.env["ufi.vehicle"].with_user(user).has_access("read"):
                car.with_user(user).read(["trip_count", "yard_stay_count", "inspection_count", "repair_count",
                                          "charge_count", "invoice_count", "complaint_count", "journey_progress"])
            if self.env["ufi.booking"].with_user(user).has_access("read"):
                booking.with_user(user).read(["customer_count", "charge_count", "invoice_count", "bill_count",
                                              "drayage_count", "cutoff_status", "fill_percent", "guide_leg2_done"])

    def test_add_cars_wizard_and_invoice_booking(self):
        Sample = self.env["ufi.sample.data"]
        if Sample.is_loaded():
            Sample.unload()
        Sample.load()
        booking = self.env.ref("ufi_sample.bkg_khi")
        self.assertIn("Scan each car", booking.next_step)
        self.assertIn("o_ufi_slot_free", booking.space_html)
        car = self.env.ref("ufi_sample.car_7")  # Durban customer, not on the booking yet
        car.destination_port_id = booking.pod_id
        wizard = self.env["ufi.booking.add.cars"].with_context(default_booking_id=booking.id).create({
            "vehicle_ids": [Command.set(car.ids)]})
        self.assertEqual(wizard.freight_price, 95000, "Price comes from the booking's per-car customer")
        self.assertIn(car.partner_id.name, wizard.new_customer_names)
        wizard.action_add()
        self.assertEqual(car.booking_id, booking)
        self.assertIn(car.partner_id, booking.customer_line_ids.partner_id)
        too_many = self.env["ufi.vehicle"].search([("booking_id", "=", False), ("state", "in", ("in_yard", "ready"))])
        too_many.destination_port_id = booking.pod_id
        if len(too_many) > booking.free_places:
            wizard = self.env["ufi.booking.add.cars"].with_context(default_booking_id=booking.id).create({
                "vehicle_ids": [Command.set(too_many.ids)]})
            with self.assertRaises(UserError):
                wizard.action_add()
        # invoice every waiting line of a booking and its cars in one go
        mba = self.env.ref("ufi_sample.bkg_mba")
        self.assertTrue(mba.to_invoice_amount)
        action = mba.action_ui_invoice()
        self.assertEqual(action["res_model"], "account.move")
        self.assertFalse(mba._ui_waiting_charges())

    def test_month_end_accruals(self):
        Sample = self.env["ufi.sample.data"]
        if Sample.is_loaded():
            Sample.unload()
        Sample.load()
        Account = self.env["account.account"]
        accrued = Account.create({"name": "Accrued costs", "code": "219001", "account_type": "liability_current"})
        expense = self.company_data["default_account_expense"]
        for stype in ("inspection", "repair", "transport", "drayage"):
            self.env["ufi.charge"]._find_product(stype).product_tmpl_id.with_company(self.env.company) \
                .property_account_expense_id = expense
        wizard = self.env["ufi.accrual.wizard"].create({
            "date": fields.Date.today(), "journal_id": self.company_data["default_journal_misc"].id,
            "accrued_account_id": accrued.id})
        self.assertGreater(wizard.item_count, 0)
        action = wizard.action_create()
        moves = self.env["account.move"].browse(action["domain"][0][2])
        self.assertEqual(len(moves), 2)
        accrual = moves.filtered(lambda m: m.date == fields.Date.today())
        self.assertAlmostEqual(sum(accrual.line_ids.filtered(lambda l: l.account_id == accrued).mapped("credit")),
                               wizard.total)
        self.assertTrue(all(m.state == "draft" for m in moves))
        moves.action_post()

    def test_easy_scenarios(self):
        """Run-down fixes: one-button WIP setup, carrier bill confirmed from the booking, whole container
        chosen in Add cars, scan refuses a car not in the yard, RoRo gets a B/L, close needs complete money."""
        company = self.env.company
        company.write({"ufi_wip_account_id": False, "ufi_freight_cost_account_id": False,
                       "ufi_unrecovered_account_id": False, "ufi_wip_journal_id": False})
        port = self.env["ufi.port"].create({"name": "EZ port", "code": "EZPRT"})
        carrier = self.env["res.partner"].create({"name": "EZ line", "ufi_is_carrier": True})
        booking = self.env["ufi.booking"].create({"carrier_id": carrier.id, "carrier_reference": "EZ-1",
                                                  "pod_id": port.id, "carrier_cost": 200000, "cutoff": fields.Datetime.now() + timedelta(days=7)})
        booking.action_confirm()
        self.assertTrue(booking.guide_setup_missing)
        booking.action_guide_setup_accounts()
        booking.invalidate_recordset()
        self.assertFalse(booking.guide_setup_missing)
        self.assertTrue(company.ufi_wip_account_id and company.ufi_wip_journal_id)
        booking.action_create_carrier_bill()
        booking.action_guide_confirm_carrier_bill()
        booking.invalidate_recordset()
        self.assertEqual(booking.guide_bill_state, "posted")
        # whole container from the Add cars window
        cust = self.env["res.partner"].create({"name": "EZ cust"})
        make = self.env["ufi.car.make"].create({"name": "EZ make"})
        model = self.env["ufi.car.model"].create({"name": "EZ model", "make_id": make.id})
        cars = self.env["ufi.vehicle"].create([{"chassis_number": f"EZ{i}", "partner_id": cust.id, "make_id": make.id,
                                                "model_id": model.id, "destination_port_id": port.id,
                                                "state": "in_yard" if i else "pickup"} for i in range(2)])
        wizard = self.env["ufi.booking.add.cars"].with_context(default_booking_id=booking.id).create(
            {"booking_id": booking.id, "vehicle_ids": [Command.set(cars.ids)], "mode": "whole",
             "freight_price": 500000})
        self.assertTrue(wizard.can_whole)
        wizard.action_add()
        self.assertEqual(booking.customer_line_ids.mode, "whole")
        scan = self.env["ufi.vanning.scan"]
        with self.assertRaises(UserError):
            scan.create({"booking_id": booking.id, "chassis_number": "EZ0"}).action_scan()  # still on the way
        scan.create({"booking_id": booking.id, "chassis_number": "EZ1"}).action_scan()
        # RoRo: the B/L takes the RoRo booking itself
        roro = self.env["ufi.booking"].create({"booking_type": "roro", "carrier_id": carrier.id, "max_cars": 0,
                                               "carrier_reference": "EZ-R", "pod_id": port.id})
        roro.action_confirm()
        action = roro.action_guide_bl()
        self.assertEqual(action["context"], {"default_roro_booking_ids": [(6, 0, roro.ids)]})
        bl = self.env["ufi.bl"].create({"name": "EZ-RORO-BL", "roro_booking_ids": [Command.set(roro.ids)]})
        self.assertEqual(bl.booking_ids, roro)
        roro.write({"state": "closed", "export_papers_done": True})
        bl.action_issue()
        self.assertTrue(roro.bl_issued)
        # a booking with lines still to invoice cannot be closed
        booking.write({"container_number": "EZCU1", "seal_number": "S"})
        booking.vehicle_ids.filtered(lambda v: not v.loaded).booking_id = False
        booking.action_close_vanning()
        booking.write({"state": "shipped", "bl_released": True})
        with self.assertRaises(UserError):
            booking.action_done()

    def test_fewer_steps(self):
        """One press per step: record carrier bill (made + confirmed), issue B/L (papers done + B/L made + issued),
        Sailed records the container back at port, Invoice customers (made + confirmed), papers ready = ready."""
        self.env.company.write({"ufi_wip_account_id": False, "ufi_wip_journal_id": False})
        port = self.env["ufi.port"].create({"name": "FS port", "code": "FSPRT"})
        carrier = self.env["res.partner"].create({"name": "FS line", "ufi_is_carrier": True})
        cust = self.env["res.partner"].create({"name": "FS cust"})
        make = self.env["ufi.car.make"].create({"name": "FS make"})
        model = self.env["ufi.car.model"].create({"name": "FS model", "make_id": make.id})
        yard = self.env["ufi.yard"].create({"name": "FS yard"})
        car = self.env["ufi.vehicle"].create({"chassis_number": "FS1", "partner_id": cust.id, "make_id": make.id,
                                              "model_id": model.id, "destination_port_id": port.id})
        stay = self.env["ufi.yard.stay"].create({"vehicle_id": car.id, "yard_id": yard.id})
        stay.action_check_in(slot="A-1")
        car.action_papers_ready()
        self.assertEqual(car.state, "ready")
        booking = self.env["ufi.booking"].create({"carrier_id": carrier.id, "carrier_reference": "FS-1",
                                                  "pod_id": port.id, "carrier_cost": 70000, "max_cars": 1, "cutoff": fields.Datetime.now() + timedelta(days=7)})
        self.assertEqual(booking.state, "open")
        booking.action_guide_record_carrier_bill()  # also sets up the missing WIP accounts
        booking.invalidate_recordset()
        self.assertEqual(booking.guide_bill_state, "posted")
        self.assertAlmostEqual(booking.wip_balance, 70000)
        booking.customer_line_ids = [Command.create({"partner_id": cust.id, "freight_price": 90000})]
        car.booking_id = booking
        self.env["ufi.vanning.scan"].create({"booking_id": booking.id, "chassis_number": "FS1"}).action_scan()
        booking.write({"container_number": "FSCU1", "seal_number": "S1"})
        booking.action_close_vanning()
        booking.bl_number = "FS-BL-1"
        booking.action_guide_issue_bl()
        self.assertTrue(booking.export_papers_done and booking.bl_issued)
        self.assertEqual(booking.bl_ids.name, "FS-BL-1")
        booking.action_sail()
        self.assertTrue(booking.container_return_date)
        booking.action_guide_invoice_confirm()
        invoices = booking._ui_moves().filtered(lambda m: m.move_type == "out_invoice")
        self.assertEqual(set(invoices.mapped("state")), {"posted"})
        booking.house_bl_ids.action_release_early()
        booking.action_done()
        self.assertEqual(booking.state, "done")
