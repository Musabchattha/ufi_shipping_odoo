"""Destination country on bookings, the stage of every container, and the count per country and stage."""
from odoo import api, fields, models, tools

STAGES = [
    ("draft", "Booking not confirmed"),
    ("to_collect", "Empty at port, to collect"),
    ("in_yard", "In yard, for vanning"),
    ("ready", "Loaded, ready for drayage to port"),
    ("at_port", "Loaded, at port"),
    ("sailed", "Sailed"),
    ("done", "Finished"),
    ("cancel", "Cancelled"),
]
MAIN_STAGES = ["to_collect", "in_yard", "ready", "at_port", "sailed"]
CLOSED = ("closed", "shipped", "done")


class UfiBookingDestination(models.Model):
    _inherit = "ufi.booking"

    destination_country_id = fields.Many2one(
        "res.country", "Destination country", compute="_compute_destination_country", store=True, readonly=False,
        tracking=True, index=True,
        help="Filled from the destination port. For a country without its own port (for example Uganda), choose the "
             "country here and the port the ship goes to below.")

    @api.depends("pod_id", "pod_id.country_id")
    def _compute_destination_country(self):
        for rec in self:
            rec.destination_country_id = rec._country_for_port()

    def _country_has_port(self, country):
        return bool(country and self.env["ufi.port"].search_count([("country_id", "=", country.id)], limit=1))

    def _country_for_port(self):
        """The port's country, but a country without ports (shipped through a neighbour) stays as chosen."""
        self.ensure_one()
        current, port_country = self.destination_country_id, self.pod_id.country_id
        if not port_country or (current and not self._country_has_port(current)):
            return current
        return port_country

    @api.onchange("destination_country_id")
    def _onchange_destination_country(self):
        country = self.destination_country_id
        if country and self.pod_id.country_id != country:
            ports = self.env["ufi.port"].search([("country_id", "=", country.id)])
            if ports:  # one port: choose it; several: ask
                self.pod_id = ports if len(ports) == 1 else False


class UfiContainerStage(models.Model):
    _inherit = "ufi.booking.container"

    destination_country_id = fields.Many2one(related="booking_id.destination_country_id", store=True, index=True)
    stage = fields.Selection(STAGES, compute="_compute_stage", store=True, index=True, group_expand="_expand_stages")
    cutoff = fields.Datetime(related="booking_id.cutoff", string="Cut-off")

    @api.depends("booking_id.state", "booking_id.container_count", "empty_in_date", "returned_date", "loaded_count",
                 "car_count", "container_number", "seal_number")
    def _compute_stage(self):
        for rec in self:
            state = rec.booking_id.state
            if state in ("cancel", "done"):
                rec.stage = state
            elif state == "shipped":
                rec.stage = "sailed"
            elif rec.returned_date:
                rec.stage = "at_port"
            elif rec.loaded_count and rec._ready_for_port():
                rec.stage = "ready"
            elif rec.empty_in_date or rec.loaded_count:
                rec.stage = "in_yard"
            else:
                rec.stage = "draft" if state == "draft" else "to_collect"

    @api.model
    def _expand_stages(self, stages, domain):
        return MAIN_STAGES + [s for s in stages if s not in MAIN_STAGES]

    def action_open_booking(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "res_model": "ufi.booking", "res_id": self.booking_id.id,
                "views": [[False, "form"]], "name": self.booking_id.display_name}


class UfiDestinationReport(models.Model):
    """One line per destination country: how many containers are booked for it, and where they are now."""
    _name = "ufi.destination.report"
    _description = "Containers by destination country"
    _auto = False
    _order = "total desc, id"
    _rec_name = "destination_country_id"
    _depends = {"ufi.booking.container": ["stage", "destination_country_id", "company_id"]}

    destination_country_id = fields.Many2one("res.country", "Destination country", readonly=True)
    company_id = fields.Many2one("res.company", readonly=True)
    total = fields.Integer("Containers booked", readonly=True)
    to_collect = fields.Integer("Empty at port, to collect", readonly=True)
    in_yard = fields.Integer("In yard, for vanning", readonly=True)
    ready = fields.Integer("Ready for drayage to port", readonly=True)
    at_port = fields.Integer("Loaded, at port", readonly=True)
    sailed = fields.Integer(readonly=True)

    def init(self):
        tools.drop_view_if_exists(self.env.cr, self._table)
        counts = ", ".join(f"COUNT(*) FILTER (WHERE stage = '{s}') AS {s}" for s in MAIN_STAGES)
        self.env.cr.execute(f"""
            CREATE OR REPLACE VIEW {self._table} AS (
                SELECT MIN(id) AS id, destination_country_id, company_id, COUNT(*) AS total, {counts}
                  FROM ufi_booking_container
                 WHERE stage IN ({", ".join(f"'{s}'" for s in MAIN_STAGES)})
              GROUP BY destination_country_id, company_id
            )
        """)

    def action_open_containers(self):
        """The containers behind the line, in columns by stage."""
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id("ufi_shipping.action_ufi_container_board")
        return dict(action, name=f"Containers for {self.destination_country_id.name or 'no country'}",
                    domain=[("destination_country_id", "=", self.destination_country_id.id),
                            ("company_id", "=", self.company_id.id), ("stage", "in", MAIN_STAGES)], context={})
