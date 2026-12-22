from odoo import api, fields, models
from odoo.exceptions import UserError


class UfiBookingAddCars(models.TransientModel):
    """Pick cars waiting in the yard and put them on a booking in one step. Customers that are not on
    the booking yet are added as 'per car' at the freight price typed here (P2.5)."""
    _name = "ufi.booking.add.cars"
    _description = "Add cars to a booking"

    booking_id = fields.Many2one("ufi.booking", required=True, readonly=True)
    booking_type = fields.Selection(related="booking_id.booking_type")
    pod_id = fields.Many2one(related="booking_id.pod_id")
    free_places = fields.Integer(related="booking_id.free_places")
    vehicle_ids = fields.Many2many(
        "ufi.vehicle", string="Cars",
        domain="[('booking_id', '=', False), ('state', 'in', ('new', 'pickup', 'in_yard', 'ready')),"
               " ('shipping_method', '=', booking_type),"
               " '|', ('destination_port_id', '=', pod_id), ('destination_port_id', '=', False)]")
    mode = fields.Selection([("per_car", "Per car (shared container, price per car)"),
                             ("whole", "Whole container for this customer (one price)")],
                            "How is the customer charged?", default="per_car", required=True)
    can_whole = fields.Boolean(compute="_compute_new_customers")
    freight_price = fields.Monetary("Freight price", currency_field="currency_id",
                                    help="Per car, or for the whole container. Used only for customers that are "
                                         "not on the booking yet.")
    vanning_price = fields.Monetary("Vanning price per car (new customers)", currency_field="currency_id",
                                    default=lambda self: self.env["ufi.charge"]._usual_price("vanning"))
    currency_id = fields.Many2one(related="booking_id.currency_id")
    new_customer_names = fields.Char(compute="_compute_new_customers")
    line_ids = fields.One2many("ufi.booking.add.cars.line", "wizard_id", "Cars waiting")
    picked_count = fields.Integer(compute="_compute_new_customers")

    def _candidates(self, booking):
        domain = [("booking_id", "=", False), ("state", "in", ("new", "pickup", "in_yard", "ready")),
                  ("shipping_method", "=", booking.booking_type),
                  "|", ("destination_port_id", "=", booking.pod_id.id), ("destination_port_id", "=", False)]
        cars = self.env["ufi.vehicle"].search(domain)
        order = {"ready": 0, "in_yard": 1, "pickup": 2, "new": 3}
        return cars.sorted(lambda c: (order.get(c.state, 9), -(c.waiting_days or 0), c.id))

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        booking = self.env["ufi.booking"].browse(res.get("booking_id") or self.env.context.get("default_booking_id"))
        if booking:
            per_car = booking.customer_line_ids.filtered(lambda l: l.mode == "per_car")[:1]
            if per_car:
                res.setdefault("freight_price", per_car.freight_price)
                res["vanning_price"] = per_car.vanning_price
            elif booking.suggested_price and booking.max_cars:
                res.setdefault("freight_price", round(booking.suggested_price / booking.max_cars, -3))
            if "line_ids" in fields_list:
                res["line_ids"] = [(0, 0, {"vehicle_id": car.id}) for car in self._candidates(booking)]
        return res

    def _picked(self):
        return self.vehicle_ids | self.line_ids.filtered("pick").vehicle_id

    @api.depends("vehicle_ids", "booking_id", "line_ids.pick")
    def _compute_new_customers(self):
        for rec in self:
            picked = rec._picked()
            new = picked.partner_id - rec.booking_id.customer_line_ids.partner_id
            rec.new_customer_names = ", ".join(new.mapped("name"))
            rec.picked_count = len(picked)
            # whole container: one customer only, on an empty container booking
            rec.can_whole = (rec.booking_type == "container" and len(new) == 1 and len(picked.partner_id) == 1
                             and not rec.booking_id.customer_line_ids)

    def action_add(self):
        self.ensure_one()
        booking = self.booking_id
        cars = self._picked()
        if booking.state not in ("draft", "open", "vanning"):
            raise UserError("Cars can only be added while the booking is filling.")
        if not cars:
            raise UserError("Pick at least one car.")
        if booking.booking_type == "container" and len(cars) > booking.free_places:
            raise UserError(f"Only {booking.free_places} place(s) are free on {booking.name}. "
                            "Pick fewer cars or raise the maximum on the booking.")
        new_partners = cars.partner_id - booking.customer_line_ids.partner_id
        if new_partners and self.freight_price <= 0:
            raise UserError("Type the freight price per car for the new customers: "
                            + ", ".join(new_partners.mapped("name")))
        mode = self.mode if self.can_whole else "per_car"
        if new_partners:
            booking.customer_line_ids = [(0, 0, {
                "partner_id": p.id, "mode": mode, "freight_price": self.freight_price,
                "vanning_price": self.vanning_price}) for p in new_partners]
        cars.write({"booking_id": booking.id})
        return {"type": "ir.actions.act_window_close"}


class UfiBookingAddCarsLine(models.TransientModel):
    _name = "ufi.booking.add.cars.line"
    _description = "Car offered for a booking"

    wizard_id = fields.Many2one("ufi.booking.add.cars", required=True, ondelete="cascade")
    pick = fields.Boolean("Add")
    vehicle_id = fields.Many2one("ufi.vehicle", "Car", required=True, readonly=True)
    partner_id = fields.Many2one(related="vehicle_id.partner_id")
    model_id = fields.Many2one(related="vehicle_id.model_id")
    state = fields.Selection(related="vehicle_id.state")
    yard_slot = fields.Char(related="vehicle_id.yard_slot")
    waiting_days = fields.Integer(related="vehicle_id.waiting_days")
    export_papers_ready = fields.Boolean(related="vehicle_id.export_papers_ready")
    inspection_result = fields.Selection(related="vehicle_id.inspection_result")
