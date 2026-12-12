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
