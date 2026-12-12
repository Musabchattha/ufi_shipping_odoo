"""Several containers on one booking. Each container has its own number, seal, size, places and cars.

The booking keeps the carrier, dates, customers, cost (WIP) and invoices for all its containers.
A B/L can cover any containers, also from different bookings (see bl.py).
"""
from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError


class UfiBookingContainer(models.Model):
    _name = "ufi.booking.container"
    _description = "Container on a booking"
    _order = "booking_id, sequence, id"
    _rec_names_search = ["container_number", "booking_id.name"]

    booking_id = fields.Many2one("ufi.booking", required=True, ondelete="cascade", index=True)
    sequence = fields.Integer(default=10)
    name = fields.Char(compute="_compute_name")
    container_number = fields.Char()
    seal_number = fields.Char()
    container_size = fields.Selection([("20", "20ft"), ("40", "40ft"), ("40hc", "40ft HC")], default="40")
    max_cars = fields.Integer("Places", default=7, help="1 to 7 cars, depending on car sizes.")
    vehicle_ids = fields.One2many("ufi.vehicle", "container_id", "Cars")
    car_count = fields.Integer("Car count", compute="_compute_cars", store=True)
    loaded_count = fields.Integer("Loaded", compute="_compute_cars", store=True)
    free_places = fields.Integer(compute="_compute_cars", store=True)
    bl_ids = fields.Many2many("ufi.bl", "ufi_bl_container_rel", "container_id", "bl_id", "Bills of lading", copy=False)
    bl_number = fields.Char("B/L", compute="_compute_bl")
    state = fields.Selection(related="booking_id.state")
    carrier_id = fields.Many2one(related="booking_id.carrier_id")
    pod_id = fields.Many2one(related="booking_id.pod_id")
    company_id = fields.Many2one(related="booking_id.company_id", store=True)

    @api.depends("container_number", "booking_id.name", "sequence")
    def _compute_name(self):
        for rec in self:
            if rec.container_number:
                rec.name = rec.container_number
            else:
                siblings = rec.booking_id.container_ids
                pos = (list(siblings).index(rec) + 1) if rec in siblings else 1
                rec.name = f"{rec.booking_id.name or 'New'} container {pos}"

    @api.depends("vehicle_ids", "vehicle_ids.loaded", "max_cars")
    def _compute_cars(self):
        for rec in self:
            rec.car_count = len(rec.vehicle_ids)
            rec.loaded_count = len(rec.vehicle_ids.filtered("loaded"))
            rec.free_places = max(rec.max_cars - rec.car_count, 0)

    def _compute_bl(self):
        for rec in self:
            rec.bl_number = ", ".join(rec.bl_ids.filtered(lambda b: b.state != "cancel").mapped("name")) or False

    @api.constrains("max_cars", "vehicle_ids")
    def _check_places(self):
        for rec in self:
            if not 1 <= rec.max_cars <= 7:
                raise ValidationError("A container holds 1 to 7 cars.")
            if len(rec.vehicle_ids) > rec.max_cars:
                raise ValidationError(f"{rec.name} holds at most {rec.max_cars} cars.")

    def unlink(self):
        if self.vehicle_ids.filtered("loaded"):
            raise UserError("This container has loaded cars. Unload them first.")
        return super().unlink()


class UfiVehicleContainer(models.Model):
    _inherit = "ufi.vehicle"

    container_id = fields.Many2one("ufi.booking.container", "Container", index=True, copy=False,
                                   domain="[('booking_id', '=', booking_id)]")
    container_number = fields.Char(related="container_id.container_number", store=True)

    def write(self, vals):
        res = super().write(vals)
        if "booking_id" in vals:
            self.filtered(lambda v: v.container_id and v.container_id.booking_id != v.booking_id).write(
                {"container_id": False})
        return res


class UfiBookingContainers(models.Model):
    _inherit = "ufi.booking"

    container_ids = fields.One2many("ufi.booking.container", "booking_id", "Containers")
    container_count = fields.Integer("Number of containers", compute="_compute_container_info", store=True)
    max_cars = fields.Integer(compute="_compute_container_info", store=True, readonly=False)
    container_number = fields.Char(compute="_compute_container_info", store=True, readonly=False,
                                   inverse="_inverse_container_number")
    seal_number = fields.Char(compute="_compute_container_info", store=True, readonly=False,
                              inverse="_inverse_container_number")

    @api.depends("container_ids", "container_ids.max_cars", "container_ids.container_number",
                 "container_ids.seal_number")
    def _compute_container_info(self):
        for rec in self:
            lines = rec.container_ids
            rec.container_count = len(lines)
            if lines:
                rec.max_cars = sum(lines.mapped("max_cars"))
                rec.container_number = ", ".join(n for n in lines.mapped("container_number") if n) or False
                rec.seal_number = ", ".join(n for n in lines.mapped("seal_number") if n) or False
            else:
                rec.max_cars = rec.max_cars
                rec.container_number = rec.container_number
                rec.seal_number = rec.seal_number

    def _inverse_container_number(self):
        """Typing one number on the booking fills its only container (one-container bookings)."""
        for rec in self.filtered(lambda b: b.booking_type == "container"):
            if len(rec.container_ids) > 1:
                continue
            vals = {"container_number": rec.container_number, "seal_number": rec.seal_number}
            if rec.container_ids:
                rec.container_ids.write(vals)
            else:
                rec._ufi_first_container(vals)

    def _ufi_first_container(self, extra=None):
        self.ensure_one()
        vals = {"booking_id": self.id, "container_size": self.container_size or "40",
                "max_cars": min(max(self.max_cars or 7, 1), 7)}
        vals.update(extra or {})
        return self.env["ufi.booking.container"].create(vals)

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        for rec in records.filtered(lambda b: b.booking_type == "container" and not b.container_ids):
            rec._ufi_first_container({"container_number": rec.container_number, "seal_number": rec.seal_number})
        return records

    @api.constrains("max_cars", "booking_type")
    def _check_max_cars(self):
        for rec in self:
            if rec.booking_type == "container" and not 1 <= rec.max_cars <= 7 * max(len(rec.container_ids), 1):
                raise ValidationError("A container holds 1 to 7 cars.")

    def write(self, vals):
        # the places come from the container lines; a stale total from the form must not fight them
        if "max_cars" in vals and len(self) == 1 and self.container_ids and (
                "container_ids" in vals or len(self.container_ids) > 1 or not 1 <= vals["max_cars"] <= 7):
            vals = dict(vals)
            vals.pop("max_cars")
        res = super().write(vals)
        # one-container booking: changing the places on the booking changes its container
        if "max_cars" in vals and not self.env.context.get("ufi_from_container"):
            for rec in self.filtered(lambda b: len(b.container_ids) == 1 and b.container_ids.max_cars != vals["max_cars"]):
                rec.container_ids.max_cars = vals["max_cars"]
        if "container_size" in vals:
            self.container_ids.filtered(lambda c: not c.vehicle_ids.filtered("loaded")).write(
                {"container_size": vals["container_size"]})
        return res

    def action_add_container(self):
        self.ensure_one()
        if self.state not in ("draft", "open", "vanning"):
            raise UserError("Containers can only be added before the booking is closed.")
        self._ufi_first_container({"container_number": False, "seal_number": False})
        return True

    def _ufi_assign_containers(self):
        """Loaded cars without a container go to the only container, or to the first one with room."""
        for rec in self.filtered(lambda b: b.booking_type == "container"):
            if not rec.container_ids:
                rec._ufi_first_container({"container_number": rec.container_number, "seal_number": rec.seal_number})
            for car in rec.vehicle_ids.filtered(lambda v: v.loaded and not v.container_id):
                box = rec.container_ids.filtered(lambda c: c.free_places > 0)[:1]
                if len(rec.container_ids) > 1 or not box:
                    raise UserError(f"Car {car.chassis_number} is loaded but has no container. "
                                    "Scan it again and pick its container.")
                car.container_id = box

    def action_close_vanning(self):
        for rec in self.filtered(lambda b: b.booking_type == "container" and b.state in ("open", "vanning")):
            missing = rec.vehicle_ids.filtered(lambda v: not v.loaded)
            if not missing:
                rec._ufi_assign_containers()
                used = rec.container_ids.filtered("loaded_count")
                bad = used.filtered(lambda c: not c.container_number or not c.seal_number)
                if bad:
                    raise UserError("Type the container number and seal number for: "
                                    + ", ".join(bad.mapped("name")) + ".")
        return super().action_close_vanning()
