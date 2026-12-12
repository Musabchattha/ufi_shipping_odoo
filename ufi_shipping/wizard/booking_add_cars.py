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
    freight_price = fields.Monetary("Freight price per car (new customers)", currency_field="currency_id",
                                    help="Used only for customers that are not on the booking yet.")
    vanning_price = fields.Monetary("Vanning price per car (new customers)", currency_field="currency_id")
    currency_id = fields.Many2one(related="booking_id.currency_id")
    new_customer_names = fields.Char(compute="_compute_new_customers")

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        booking = self.env["ufi.booking"].browse(res.get("booking_id") or self.env.context.get("default_booking_id"))
        if booking:
            per_car = booking.customer_line_ids.filtered(lambda l: l.mode == "per_car")[:1]
            if per_car:
                res.setdefault("freight_price", per_car.freight_price)
                res.setdefault("vanning_price", per_car.vanning_price)
            elif booking.suggested_price and booking.max_cars:
                res.setdefault("freight_price", round(booking.suggested_price / booking.max_cars, -3))
        return res

    @api.depends("vehicle_ids", "booking_id")
    def _compute_new_customers(self):
        for rec in self:
            new = rec.vehicle_ids.partner_id - rec.booking_id.customer_line_ids.partner_id
            rec.new_customer_names = ", ".join(new.mapped("name"))

    def action_add(self):
        self.ensure_one()
        booking = self.booking_id
        if booking.state not in ("draft", "open", "vanning"):
            raise UserError("Cars can only be added while the booking is filling.")
        if not self.vehicle_ids:
            raise UserError("Pick at least one car.")
        if booking.booking_type == "container" and len(self.vehicle_ids) > booking.free_places:
            raise UserError(f"Only {booking.free_places} place(s) are free on {booking.name}. "
                            "Pick fewer cars or raise the maximum on the booking.")
        new_partners = self.vehicle_ids.partner_id - booking.customer_line_ids.partner_id
        if new_partners and self.freight_price <= 0:
            raise UserError("Type the freight price per car for the new customers: "
                            + ", ".join(new_partners.mapped("name")))
        if new_partners:
            booking.customer_line_ids = [(0, 0, {
                "partner_id": p.id, "mode": "per_car", "freight_price": self.freight_price,
                "vanning_price": self.vanning_price}) for p in new_partners]
        self.vehicle_ids.write({"booking_id": booking.id})
        return {"type": "ir.actions.act_window_close"}
