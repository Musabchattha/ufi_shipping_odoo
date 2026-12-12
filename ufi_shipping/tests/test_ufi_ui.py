from odoo import Command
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
        roots = self.env["ir.ui.menu"].search([("parent_id", "=", False)]).filtered(
            lambda m: m.get_external_id().get(m.id, "").startswith("ufi_shipping."))
        self.assertEqual(len(roots), 8)

        def visible_roots(group_xmlid):
            user = self.env["res.users"].create({
                "name": group_xmlid, "login": group_xmlid,
                "group_ids": [Command.set([self.env.ref(group_xmlid).id])],
                "company_id": self.env.company.id, "company_ids": [Command.set(self.env.company.ids)]})
            visible = self.env["ir.ui.menu"].with_user(user)._visible_menu_ids()
            return set(roots.filtered(lambda m: m.id in visible).mapped("name"))

        self.assertEqual(visible_roots("ufi_shipping.group_ufi_yard"), {"Yard"})
        self.assertEqual(visible_roots("ufi_shipping.group_ufi_driver"), {"Pickup & Transport"})
        self.assertEqual(visible_roots("ufi_shipping.group_ufi_accounts"), {"Dashboard", "Billing"})
        self.assertEqual(visible_roots("ufi_shipping.group_ufi_operations"),
                         {"Dashboard", "Vehicles", "Pickup & Transport", "Shipping"})
        self.assertEqual(visible_roots("ufi_shipping.group_ufi_sales"), {"Dashboard", "Sales", "Vehicles"})
        self.assertEqual(len(visible_roots("ufi_shipping.group_ufi_admin")), 8)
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
                                              "drayage_count", "cutoff_status", "fill_percent"])
