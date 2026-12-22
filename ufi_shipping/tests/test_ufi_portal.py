from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import HttpCase, new_test_user, tagged

from .test_ufi_flow import UfiCommon


@tagged("post_install", "-at_install")
class TestUfiPortal(UfiCommon, HttpCase):
    """Two customers share one container. Each signs in and sees only their own things."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        self = cls
        eta = fields.Date.today() + timedelta(days=30)
        cls.booking = cls._booking(self, max_cars=5, carrier_reference="SECRET-REF", eta=eta, carrier_cost=77777)
        cls.booking.action_confirm()
        cls.booking.customer_line_ids = [Command.create({"partner_id": cls.cust_a.id, "freight_price": 100000}),
                                         Command.create({"partner_id": cls.cust_b.id, "freight_price": 90000})]
        cls.car_a = cls._car(self, cls.cust_a, "PORT-A1")
        cls.car_b = cls._car(self, cls.cust_b, "PORT-B1")
        (cls.car_a | cls.car_b).write({"booking_id": cls.booking.id})
        for car in cls.car_a | cls.car_b:
            cls._scan(self, cls.booking, car.chassis_number)
        cls.booking.write({"container_number": "HBLU1234567", "seal_number": "S9"})
        cls.booking.action_close_vanning()
        cls.booking.bl_number = "LINE-001"
        cls.booking.action_guide_issue_bl()
        houses = cls.booking.bl_ids.house_ids
        cls.bl_a = houses.filtered(lambda h: h.partner_id == cls.cust_a)
        cls.bl_b = houses - cls.bl_a
        cls.booking.action_ui_invoice()
        invoices = cls.booking._ui_moves().filtered(lambda m: m.move_type == "out_invoice")
        invoices.action_post()
        cls.inv_a = invoices.filtered(lambda m: m.partner_id == cls.cust_a)
        cls.inv_b = invoices - cls.inv_a
        # A signs in as a contact person of the customer, B as the customer itself
        person = cls.env["res.partner"].create({"name": "Buyer of A", "parent_id": cls.cust_a.id})
        cls.user_a = new_test_user(cls.env, "portal_a", groups="base.group_portal", partner_id=person.id)
        cls.user_b = new_test_user(cls.env, "portal_b", groups="base.group_portal", partner_id=cls.cust_b.id)

    def _page(self, url, status=200):
        res = self.url_open(url)
        self.assertEqual(res.status_code, status, url)
        return res.text

    def test_each_customer_sees_own(self):
        pages = ["/my", "/my/cars", "/my/cars?stage=loaded", "/my/shipments", f"/my/shipments/{self.booking.id}",
                 "/my/bls"]
        for user, car, bl, inv, o_car, o_bl, o_inv, other in (
                ("portal_a", self.car_a, self.bl_a, self.inv_a, self.car_b, self.bl_b, self.inv_b, self.cust_b),
                ("portal_b", self.car_b, self.bl_b, self.inv_b, self.car_a, self.bl_a, self.inv_a, self.cust_a)):
            self.authenticate(user, user)
            for url in pages + [f"/my/cars/{car.id}"]:
                page = self._page(url)
                self.assertIn("BKG-" if url == "/my/shipments" else car.chassis_number, page, url)
                for secret in (o_car.chassis_number, o_bl.name, other.name, "LINE-001", "SECRET-REF", "77,777",
                               o_inv.name):
                    self.assertNotIn(secret, page, f"{user} {url}")
            self.assertIn(inv.name, self._page(f"/my/cars/{car.id}"))
            self.assertIn("HBLU1234567", self._page(f"/my/shipments/{self.booking.id}"))
            self.assertIn(bl.name, self._page("/my/bls"))
            # somebody else's numbers typed in the address bar lead nowhere
            self.assertNotIn(o_car.chassis_number, self._page(f"/my/cars/{o_car.id}"))
            self.assertTrue(self.url_open(f"/my/bls/{o_bl.id}/pdf").url.endswith("/my/bls"))
            self.assertNotIn(o_inv.name, self._page(f"/my/invoices/{o_inv.id}"))
            self.assertIn(inv.name, self._page("/my/invoices"))
            paper = self._page(f"/my/invoices/{inv.id}?report_type=html")
            self.assertIn(inv.name, paper)
            self.assertNotIn("Proforma", paper)
            self.assertNotIn("Pay overdue", self._page("/my/invoices"))
            self.assertNotIn(o_inv.name, self._page("/my/invoices"))
            self.assertNotIn(o_car.chassis_number, self._page(f"/my/cars?search={o_car.chassis_number}").replace(
                f'value="{o_car.chassis_number}"', "").replace(f"search={o_car.chassis_number}", ""))

    def test_no_rights_on_records(self):
        """Even asking the server directly gives a customer nothing."""
        for model in [name for name in self.env if name.startswith("ufi.")]:
            if not self.env[model]._abstract:
                self.assertFalse(self.env[model].with_user(self.user_a).has_access("read"), model)
        with self.assertRaises(AccessError):
            self.car_a.with_user(self.user_a).read(["profit"])
        with self.assertRaises(AccessError):
            self.cust_b.with_user(self.user_a).action_ufi_portal_access()
        self.url_open("/web/session/logout")
        self.assertIn("/web/login", self.url_open("/my/cars").url)

    def test_customer_pdf(self):
        self.authenticate("portal_a", "portal_a")
        res = self.url_open(f"/my/bls/{self.bl_a.id}/pdf")
        self.assertEqual((res.status_code, res.headers["Content-Type"]), (200, "application/pdf"))

    def test_stages_and_copy(self):
        self.assertEqual(self.car_a._portal_stage(), "loaded")
        self.booking.action_sail()
        self.assertEqual(self.car_a._portal_stage(), "sailed")
        self.assertEqual(self.booking.sudo()._portal_data(self.car_a)[0]["label"], "On the way")
        self.assertEqual(self.bl_a._portal_data()[0]["label"], "Waiting for payment")
        self.assertEqual(self.bl_a.with_context(ufi_portal_copy=True)._print_copies(), ["COPY - NOT RELEASED"])
        self.bl_a.action_release_early()
        self.assertEqual(self.bl_a._portal_data()[0]["label"], "Released")
        # the customer gets a copy, never the originals
        self.assertEqual(self.bl_a.with_context(ufi_portal_copy=True)._print_copies(), ["COPY - NON-NEGOTIABLE"])
        self.assertEqual(len(self.bl_a._print_copies()), 4)
        self.car_a.action_close()
        self.assertEqual(self.car_a._portal_stage(), "arrived")
        # a draft booking is not shown
        new = self._booking(carrier_reference=False)
        new.customer_line_ids = [Command.create({"partner_id": self.cust_a.id, "freight_price": 1})]
        waiting = self._car(self.cust_a, "PORT-A2")
        waiting.booking_id = new
        new.state = "draft"
        self.assertFalse(waiting._portal_data()[0]["shipment_id"])

    def test_invite(self):
        sales = new_test_user(self.env, "inviter", groups="base.group_user,ufi_shipping.group_ufi_sales")
        yard = new_test_user(self.env, "gate", groups="base.group_user")
        yard.group_ids = [Command.set([self.env.ref("base.group_user").id, self.env.ref("ufi_shipping.group_ufi_yard").id])]
        self.env["ir.mail_server"].search([]).active = False
        self.assertEqual(self.env["ir.config_parameter"].get_param("auth_signup.invitation_scope"), "b2b")
        Invite = self.env["ufi.portal.invite"]
        action = self.cust_c.with_user(sales).action_ufi_portal_access()
        invite = Invite.with_user(sales).browse(action["res_id"])
        with self.assertRaises(UserError):
            invite.action_give_access()  # no email yet
        invite.email = "karachi@example.com"
        invite.action_give_access()
        user = self.cust_c.user_ids
        self.assertEqual((user.login, user.share, self.cust_c.ufi_portal_state), ("karachi@example.com", True, "invited"))
        self.assertFalse(user.has_group("base.group_user"))
        self.assertIn("token=", invite.link)
        # the customer opens the link, chooses a password and lands on the portal
        path = invite.link[invite.link.index("/web/"):]
        page = self._page(path)
        self.assertIn("karachi@example.com", page)
        invite.action_stop_access()
        self.assertFalse(user.active)
        self.assertEqual(self.cust_c.ufi_portal_state, "none")
        invite.action_give_access()
        self.assertTrue(user.active)
        # never a password link for staff, and not from somebody without the right
        for partner, who, error in ((yard.partner_id, sales, UserError), (self.env.ref("base.user_admin").partner_id, sales, UserError),
                                    (self.cust_a, yard, AccessError)):
            with self.assertRaises(error):
                partner.with_user(who).action_ufi_portal_access()
                Invite.with_user(who).create({"partner_id": partner.id, "email": "x@example.com"}).action_give_access()
            with self.assertRaises(error):
                Invite.with_user(who).create({"partner_id": partner.id}).action_new_link()
