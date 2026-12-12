from odoo import fields, models


class ResPartner(models.Model):
    _inherit = "res.partner"

    ufi_is_carrier = fields.Boolean("Shipping line / RoRo carrier")
    ufi_is_inspection_company = fields.Boolean("Inspection company")
    ufi_is_auction_house = fields.Boolean("Auction house")
    ufi_is_transport_vendor = fields.Boolean("Transport / drayage vendor")
    ufi_is_lender = fields.Boolean("Group-company lender",
                                   help="Tokyo Investments, Uni Tokyo, Chairman. Loans are kept "
                                        "in separate liability accounts (see P1.10).")
    ufi_parking_free_days = fields.Integer("Parking free days", default=-1,
                                           help="-1 means use the company default.")
    ufi_parking_rate = fields.Monetary("Parking rate per day", currency_field="currency_id",
                                       help="0 means use the company default.")
    ufi_vehicle_ids = fields.One2many("ufi.vehicle", "partner_id", "Cars")
    ufi_vehicle_count = fields.Integer(compute="_compute_ufi_vehicle_count")

    def _compute_ufi_vehicle_count(self):
        data = self.env["ufi.vehicle"].sudo()._read_group([("partner_id", "in", self.ids)], ["partner_id"], ["__count"])
        counts = {p.id: c for p, c in data}
        for rec in self:
            rec.ufi_vehicle_count = counts.get(rec.id, 0)

    def ufi_get_parking_terms(self):
        self.ensure_one()
        company = self.env.company
        free = self.ufi_parking_free_days if self.ufi_parking_free_days >= 0 else company.ufi_parking_free_days
        rate = self.ufi_parking_rate or company.ufi_parking_rate
        return free, rate

    def action_ufi_open_vehicles(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window", "name": "Cars", "res_model": "ufi.vehicle",
            "view_mode": "list,kanban,form", "domain": [("partner_id", "=", self.id)],
            "context": {"default_partner_id": self.id},
        }
