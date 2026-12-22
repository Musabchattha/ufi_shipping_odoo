from odoo import api, fields, models


class UfiPort(models.Model):
    _name = "ufi.port"
    _description = "Port"
    _order = "name"

    name = fields.Char(required=True)
    code = fields.Char(help="UN/LOCODE, for example PKKHI for Karachi.")
    country_id = fields.Many2one("res.country")
    roro_service = fields.Boolean("RoRo service")
    active = fields.Boolean(default=True)

    _code_uniq = models.Constraint("UNIQUE(code)", "The port code must be unique.")

    def _fill_country(self):
        """A port code starts with its country: KEMBA is Mombasa, Kenya."""
        for port in self.filtered(lambda p: not p.country_id and len((p.code or "").strip()) == 5):
            port.country_id = self.env["res.country"].search(
                [("code", "=", port.code.strip()[:2].upper())], limit=1)

    @api.onchange("code")
    def _onchange_code(self):
        self._fill_country()

    @api.model_create_multi
    def create(self, vals_list):
        ports = super().create(vals_list)
        ports._fill_country()
        return ports


class UfiVessel(models.Model):
    _name = "ufi.vessel"
    _description = "Vessel"
    _order = "name"

    name = fields.Char(required=True)
    carrier_id = fields.Many2one("res.partner", "Shipping line", domain=[("ufi_is_carrier", "=", True)])
    imo = fields.Char("IMO number")
    is_roro = fields.Boolean("RoRo vessel")
    active = fields.Boolean(default=True)


class UfiYard(models.Model):
    _name = "ufi.yard"
    _description = "Yard"
    _order = "name"

    name = fields.Char(required=True)
    code = fields.Char()
    address = fields.Char()
    capacity = fields.Integer("Parking places")
    zone_ids = fields.One2many("ufi.yard.zone", "yard_id", "Zones")
    active = fields.Boolean(default=True)
    company_id = fields.Many2one("res.company", default=lambda self: self.env.company)


class UfiYardZone(models.Model):
    _name = "ufi.yard.zone"
    _description = "Yard zone"
    _order = "yard_id, name"

    name = fields.Char(required=True)
    yard_id = fields.Many2one("ufi.yard", required=True, ondelete="cascade")
    capacity = fields.Integer("Places")


class UfiCarMake(models.Model):
    _name = "ufi.car.make"
    _description = "Car make"
    _order = "name"

    name = fields.Char(required=True)
    model_ids = fields.One2many("ufi.car.model", "make_id", "Models")
    active = fields.Boolean(default=True)

    _name_uniq = models.Constraint("UNIQUE(name)", "This make already exists.")


class UfiCarModel(models.Model):
    _name = "ufi.car.model"
    _description = "Car model"
    _order = "make_id, name"

    name = fields.Char(required=True)
    make_id = fields.Many2one("ufi.car.make", required=True, ondelete="cascade")
    size = fields.Selection(
        [("small", "Small"), ("medium", "Medium"), ("large", "Large")],
        default="medium", help="Used to judge how many cars fit in a container.")
    active = fields.Boolean(default=True)

    @api.depends("make_id.name", "name")
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = " ".join(filter(None, [rec.make_id.name, rec.name]))


class UfiRateSheet(models.Model):
    _name = "ufi.rate.sheet"
    _description = "Freight rate sheet line"
    _order = "carrier_id, port_id, container_size, date_from desc"

    carrier_id = fields.Many2one("res.partner", "Shipping line", required=True,
                                 domain=[("ufi_is_carrier", "=", True)])
    port_id = fields.Many2one("ufi.port", "Destination port", required=True)
    container_size = fields.Selection(
        [("20", "20ft"), ("40", "40ft"), ("40hc", "40ft HC"), ("roro", "RoRo per car")],
        required=True, default="40")
    date_from = fields.Date("Valid from", required=True, default=fields.Date.today)
    date_to = fields.Date("Valid to")
    cost = fields.Monetary("Carrier cost", currency_field="currency_id")
    price = fields.Monetary("Suggested selling price", currency_field="currency_id")
    currency_id = fields.Many2one("res.currency", default=lambda self: self.env.company.currency_id, required=True)
    active = fields.Boolean(default=True)

    @api.model
    def find_rate(self, carrier, port, size, on_date=None):
        on_date = on_date or fields.Date.today()
        domain = [
            ("carrier_id", "=", carrier.id), ("port_id", "=", port.id),
            ("container_size", "=", size), ("date_from", "<=", on_date),
            "|", ("date_to", "=", False), ("date_to", ">=", on_date),
        ]
        return self.search(domain, limit=1, order="date_from desc")


class UfiComplaintCategory(models.Model):
    _name = "ufi.complaint.category"
    _description = "Complaint category"
    _order = "name"

    name = fields.Char(required=True)
    sla_hours = fields.Integer("Answer within (hours)", default=48)
    manager_id = fields.Many2one("res.users", "Manager to alert")
    active = fields.Boolean(default=True)


def is_positive_search(operator, value):
    """True when a boolean search asks for records where the field is True.
    Odoo 19 may pass ('in', [True]) instead of ('=', True)."""
    if operator in ("in", "not in"):
        values = value if isinstance(value, (list, tuple, set)) else [value]
        hit = any(bool(v) for v in values)
        return hit if operator == "in" else not hit
    if operator == "!=":
        return not bool(value)
    return bool(value)
