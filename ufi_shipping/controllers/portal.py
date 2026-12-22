from odoo import http
from odoo.exceptions import MissingError
from odoo.http import content_disposition, request
from odoo.tools import str2bool

from odoo.addons.account.controllers.portal import PortalAccount
from odoo.addons.portal.controllers.portal import pager as portal_pager

from ..models.portal import STAGES

PAGE = 30
TITLES = {"ufi_cars": "My cars", "ufi_shipments": "Shipments", "ufi_bls": "B/Ls"}


class UfiCustomerPortal(PortalAccount):
    """Customer pages. Every record is looked up among the customer's own ones, never by its number alone."""

    def _ufi_values(self, page_name, **values):
        partner = request.env.user.partner_id
        return {**self._prepare_portal_layout_values(), "page_name": page_name, "ufi_page": page_name,
                "title": f"{TITLES[page_name]} | {request.env.company.name}",
                "ufi_to_pay": partner._ufi_portal_to_pay(), **values}

    def _ufi_mine(self, records, record_id):
        record = records.filtered(lambda r: r.id == record_id)
        if not record:
            raise MissingError("This page does not exist.")
        return record

    def _get_overdue_invoice_count(self):
        """No "Pay overdue" button while UFI takes no online payments: it would lead nowhere."""
        online = request.env["ir.config_parameter"].sudo().get_param("account_payment.enable_portal_payment")
        return super()._get_overdue_invoice_count() if str2bool(online or "False", False) else 0

    @http.route()
    def home(self, **kw):
        response = super().home(**kw)
        partner = request.env.user.partner_id
        cars = partner._ufi_portal_cars()
        if cars or request.env.user._is_portal():
            stages = [car._portal_stage() for car in cars]
            open_cars = cars.filtered(lambda c: c._portal_stage() != "arrived")
            response.qcontext.update(
                ufi_home=True, ufi_page="ufi_home",
                ufi_counts=[(key, label, stages.count(key)) for key, label in STAGES],
                ufi_cars=(open_cars or cars)[:5]._portal_data(), ufi_car_total=len(cars),
                ufi_bl_count=len(partner._ufi_portal_bls()), ufi_to_pay=partner._ufi_portal_to_pay())
        return response

    @http.route(["/my/cars", "/my/cars/page/<int:page>"], type="http", auth="user", website=True)
    def ufi_cars(self, page=1, stage=None, search="", **kw):
        every = request.env.user.partner_id._ufi_portal_cars()
        words = (search or "").strip().lower()
        if words:
            every = every.filtered(lambda c: any(words in (text or "").lower() for text in (
                c.chassis_number, c.make_id.name, c.model_id.name, c.lot_number, c.loaded and c.container_number)))
        counts = dict.fromkeys(dict(STAGES), 0)
        for car in every:
            counts[car._portal_stage()] += 1
        stage = stage if stage in counts else None
        cars = every.filtered(lambda c: c._portal_stage() == stage) if stage else every
        args = {key: value for key, value in (("stage", stage), ("search", search)) if value}
        pager = portal_pager(url="/my/cars", total=len(cars), page=page, step=PAGE, url_args=args)
        return request.render("ufi_shipping.portal_cars", self._ufi_values(
            "ufi_cars", cars=cars[pager["offset"]:pager["offset"] + PAGE]._portal_data(), pager=pager, search=search,
            stage=stage, total=len(every), stages=[(key, label, counts[key]) for key, label in STAGES]))

    @http.route("/my/cars/<int:car_id>", type="http", auth="user", website=True)
    def ufi_car(self, car_id, **kw):
        partner = request.env.user.partner_id
        try:
            car = self._ufi_mine(partner._ufi_portal_cars(), car_id)
        except MissingError:
            return request.redirect("/my/cars")
        invoices = partner._ufi_portal_invoices().filtered(lambda m: car in m.invoice_line_ids.ufi_vehicle_id)
        return request.render("ufi_shipping.portal_car", self._ufi_values(
            "ufi_cars", car=car._portal_data()[0], invoices=invoices))

    @http.route("/my/shipments", type="http", auth="user", website=True)
    def ufi_shipments(self, **kw):
        cars = request.env.user.partner_id._ufi_portal_cars()
        bookings = cars._portal_booking().sorted("id", reverse=True)
        return request.render("ufi_shipping.portal_shipments", self._ufi_values(
            "ufi_shipments", shipments=bookings._portal_data(cars)))

    @http.route("/my/shipments/<int:booking_id>", type="http", auth="user", website=True)
    def ufi_shipment(self, booking_id, **kw):
        partner = request.env.user.partner_id
        cars = partner._ufi_portal_cars()
        try:
            booking = self._ufi_mine(cars._portal_booking(), booking_id)
        except MissingError:
            return request.redirect("/my/shipments")
        mine = cars.filtered(lambda c: c.booking_id == booking)
        bls = partner._ufi_portal_bls().filtered(lambda h: h.vehicle_ids & mine)
        return request.render("ufi_shipping.portal_shipment", self._ufi_values(
            "ufi_shipments", shipment=booking._portal_data(cars)[0], cars=mine._portal_data(), bls=bls._portal_data()))

    @http.route("/my/bls", type="http", auth="user", website=True)
    def ufi_bls(self, **kw):
        bls = request.env.user.partner_id._ufi_portal_bls()
        return request.render("ufi_shipping.portal_bls", self._ufi_values("ufi_bls", bls=bls._portal_data()))

    @http.route("/my/bls/<int:bl_id>/pdf", type="http", auth="user", website=True)
    def ufi_bl_pdf(self, bl_id, **kw):
        try:
            bl = self._ufi_mine(request.env.user.partner_id._ufi_portal_bls(), bl_id)
        except MissingError:
            return request.redirect("/my/bls")
        report = request.env["ir.actions.report"].sudo().with_company(bl.company_id).with_context(ufi_portal_copy=True)
        pdf = report._render_qweb_pdf("ufi_shipping.report_house_bl", bl.ids)[0]
        return request.make_response(pdf, headers=[
            ("Content-Type", "application/pdf"), ("Content-Length", len(pdf)),
            ("Content-Disposition", content_disposition(f"BL {bl.name}.pdf", disposition_type="inline"))])
