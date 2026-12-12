import re

from odoo import fields, models
from odoo.exceptions import UserError


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    ufi_vehicle_id = fields.Many2one("ufi.vehicle", "Car", index="btree_not_null")
    ufi_booking_id = fields.Many2one("ufi.booking", "Booking", index="btree_not_null")
    ufi_trip_id = fields.Many2one("ufi.trip", "Trip", index="btree_not_null")
    ufi_charge_ids = fields.One2many("ufi.charge", "invoice_line_id", "Lines to invoice")


class AccountMove(models.Model):
    _inherit = "account.move"

    def action_ufi_match_chassis(self):
        """Link bill lines to cars when the line text contains a known chassis number (P1.7)."""
        Vehicle = self.env["ufi.vehicle"]
        matched = 0
        for move in self:
            if move.state == "cancel":
                continue
            for line in move.invoice_line_ids.filtered(lambda l: not l.ufi_vehicle_id and l.name and not l.display_type):
                tokens = {t.upper() for t in re.split(r"[\s,;/()]+", line.name) if len(t) >= 6}
                if not tokens:
                    continue
                car = Vehicle.search([("chassis_number", "in", list(tokens))], limit=1)
                if car:
                    line.ufi_vehicle_id = car
                    matched += 1
        if not matched:
            raise UserError("No chassis number from the cars list was found in the bill lines.")
        return {
            "type": "ir.actions.client", "tag": "display_notification",
            "params": {"title": "Chassis numbers matched", "message": f"{matched} line(s) linked to cars.",
                       "type": "success", "sticky": False, "next": {"type": "ir.actions.act_window_close"}},
        }
