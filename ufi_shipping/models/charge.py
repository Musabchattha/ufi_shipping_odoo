from odoo import api, fields, models
from odoo.exceptions import UserError


class UfiCharge(models.Model):
    """Line to invoice: one finished service for one car (or one container), waiting for an invoice (P1.4)."""
    _name = "ufi.charge"
    _description = "Line to invoice"
    _order = "date desc, id desc"

    name = fields.Char("Description", required=True)
    date = fields.Date(default=fields.Date.context_today, required=True)
    partner_id = fields.Many2one("res.partner", "Customer", required=True, index=True)
    vehicle_id = fields.Many2one("ufi.vehicle", "Car", index=True)
    booking_id = fields.Many2one("ufi.booking", "Booking", index=True)
    trip_id = fields.Many2one("ufi.trip", "Trip", index=True)
    product_id = fields.Many2one("product.product", "Service", required=True,
                                 domain=[("ufi_service_type", "!=", False)])
    service_type = fields.Selection(related="product_id.ufi_service_type", store=True)
    quantity = fields.Float(default=1.0, digits="Product Unit")
    price_unit = fields.Monetary("Unit price", currency_field="currency_id")
    amount = fields.Monetary(compute="_compute_amount", store=True, currency_field="currency_id")
    invoice_line_id = fields.Many2one("account.move.line", "Invoice line", copy=False, readonly=True, index=True)
    invoice_id = fields.Many2one(related="invoice_line_id.move_id", string="Invoice", store=True)
    state = fields.Selection(
        [("to_invoice", "To invoice"), ("invoiced", "Invoiced"), ("cancelled", "Cancelled")],
        compute="_compute_state", store=True, default="to_invoice")
    cancelled = fields.Boolean(copy=False)
    age_days = fields.Integer("Days waiting", compute="_compute_age")
    company_id = fields.Many2one("res.company", default=lambda self: self.env.company, required=True)
    currency_id = fields.Many2one(related="company_id.currency_id")

    @api.depends("quantity", "price_unit")
    def _compute_amount(self):
        for rec in self:
            rec.amount = rec.quantity * rec.price_unit

    @api.depends("invoice_line_id", "invoice_line_id.parent_state", "cancelled")
    def _compute_state(self):
        for rec in self:
            if rec.cancelled:
                rec.state = "cancelled"
            elif rec.invoice_line_id and rec.invoice_line_id.parent_state != "cancel":
                rec.state = "invoiced"
            else:
                rec.state = "to_invoice"

    def _compute_age(self):
        today = fields.Date.context_today(self)
        for rec in self:
            rec.age_days = (today - rec.date).days if rec.state == "to_invoice" and rec.date else 0

    @api.ondelete(at_uninstall=False)
    def _unlink_if_not_invoiced(self):
        if any(rec.state == "invoiced" for rec in self):
            raise UserError("A line that is already invoiced cannot be deleted.")

    def action_cancel(self):
        if any(rec.state == "invoiced" for rec in self):
            raise UserError("A line that is already invoiced cannot be cancelled. Use a credit note.")
        self.write({"cancelled": True})

    # ------------------------------------------------------------------
    @api.model
    def _find_product(self, service_type, container_size=None):
        Product = self.env["product.product"]
        domain = [("ufi_service_type", "=", service_type)]
        product = Product
        if container_size:
            product = Product.search(domain + [("ufi_container_size", "=", container_size)], limit=1)
        if not product:
            product = Product.search(domain, limit=1)
        if not product:
            raise UserError(f"No service product is set up for '{service_type}'. "
                            "Create it under Sales > Services.")
        return product

    @api.model
    def _usual_price(self, service_type, field="list_price"):
        """The usual price (or cost) typed on the service in Sales > Services. It fills in new work and can be changed there."""
        product = self.env["product.product"].sudo().search([("ufi_service_type", "=", service_type)], limit=1)
        return product[field] if product else 0.0

    @api.model
    def _create_for(self, service_type, partner, price, vehicle=None, booking=None, trip=None,
                    qty=1.0, name=None, container_size=None):
        if not partner or not price:
            return self
        product = self._find_product(service_type, container_size)
        parts = [name or product.display_name]
        if vehicle:
            parts.append(vehicle.chassis_number)
        if booking:
            parts.append(booking.display_name)
            if booking.container_number:
                parts.append(booking.container_number)
            if booking.pod_id:
                parts.append(booking.pod_id.name)
        if trip:
            parts.append(trip.name)
        return self.create({
            "name": " / ".join(p for p in parts if p),
            "partner_id": partner.id,
            "vehicle_id": vehicle.id if vehicle else False,
            "booking_id": booking.id if booking else False,
            "trip_id": trip.id if trip else False,
            "product_id": product.id,
            "quantity": qty,
            "price_unit": price,
        })

    def action_create_invoices(self):
        """Create one draft invoice per customer from the selected waiting lines, grouped by car."""
        lines = self.filtered(lambda c: c.state == "to_invoice")
        if not lines:
            raise UserError("There is nothing left to invoice in the selected lines.")
        moves = self.env["account.move"]
        for partner in lines.partner_id:
            plines = lines.filtered(lambda c: c.partner_id == partner).sorted(
                lambda c: (c.vehicle_id.chassis_number or "", c.booking_id.display_name or "", c.id))
            invoice_lines = []
            current_section = None
            for charge in plines:
                section = charge.vehicle_id.chassis_number or (charge.booking_id and f"Booking {charge.booking_id.display_name}") or "Other services"
                if section != current_section:
                    title = section
                    if charge.vehicle_id:
                        title = f"Car {charge.vehicle_id.chassis_number} {charge.vehicle_id.make_id.name or ''} {charge.vehicle_id.model_id.name or ''}".strip()
                    invoice_lines.append((0, 0, {"display_type": "line_section", "name": title}))
                    current_section = section
                invoice_lines.append((0, 0, {
                    "product_id": charge.product_id.id,
                    "name": charge.name,
                    "quantity": charge.quantity,
                    "price_unit": charge.price_unit,
                    "ufi_vehicle_id": charge.vehicle_id.id,
                    "ufi_booking_id": charge.booking_id.id,
                    "ufi_trip_id": charge.trip_id.id,
                    "ufi_charge_ids": [(6, 0, charge.ids)],
                }))
            move = self.env["account.move"].create({
                "move_type": "out_invoice",
                "partner_id": partner.id,
                "invoice_line_ids": invoice_lines,
            })
            for line in move.invoice_line_ids.filtered("ufi_charge_ids"):
                line.ufi_charge_ids.write({"invoice_line_id": line.id})
            moves |= move
        action = self.env["ir.actions.act_window"]._for_xml_id("account.action_move_out_invoice_type")
        if len(moves) == 1:
            action.update({"views": [(False, "form")], "res_id": moves.id, "view_mode": "form"})
        else:
            action["domain"] = [("id", "in", moves.ids)]
        return action
