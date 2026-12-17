from datetime import timedelta

from odoo import api, fields, models

from .master import is_positive_search


class UfiComplaint(models.Model):
    _name = "ufi.complaint"
    _description = "Complaint"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "sla_deadline, id desc"

    name = fields.Char("Number", readonly=True, copy=False, default="New")
    subject = fields.Char(required=True)
    partner_id = fields.Many2one("res.partner", "Customer", required=True)
    vehicle_id = fields.Many2one("ufi.vehicle", "Car", domain="[('partner_id', '=', partner_id)]")
    booking_id = fields.Many2one("ufi.booking", "Booking")
    category_id = fields.Many2one("ufi.complaint.category", "Category", required=True)
    user_id = fields.Many2one("res.users", "Owner", required=True, default=lambda self: self.env.user, tracking=True)
    description = fields.Html()
    stage = fields.Selection([("new", "New"), ("in_progress", "In progress"), ("resolved", "Resolved"),
                              ("closed", "Closed")], default="new", required=True, tracking=True,
                             group_expand="_expand_stages")
    sla_deadline = fields.Datetime("Answer by", compute="_compute_sla", store=True, readonly=False)
    overdue = fields.Boolean(compute="_compute_overdue", search="_search_overdue")
    resolution = fields.Text()

    @api.model
    def _expand_stages(self, stages, domain):
        return ["new", "in_progress", "resolved", "closed"]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("name", "New") == "New":
                vals["name"] = self.env["ir.sequence"].next_by_code("ufi.complaint") or "New"
        return super().create(vals_list)

    @api.depends("category_id")
    def _compute_sla(self):
        for rec in self:
            if rec.category_id and not rec.sla_deadline:
                start = rec.create_date or fields.Datetime.now()
                rec.sla_deadline = start + timedelta(hours=rec.category_id.sla_hours or 48)

    def _compute_overdue(self):
        now = fields.Datetime.now()
        for rec in self:
            rec.overdue = bool(rec.sla_deadline and rec.sla_deadline < now and rec.stage in ("new", "in_progress"))

    def _search_overdue(self, operator, value):
        dom = [("sla_deadline", "<", fields.Datetime.now()), ("stage", "in", ("new", "in_progress"))]
        if is_positive_search(operator, value):
            return dom
        return ["!", "&"] + dom

    def action_start(self):
        self.write({"stage": "in_progress"})

    def action_resolve(self):
        self.write({"stage": "resolved"})

    def action_close(self):
        self.write({"stage": "closed"})

    @api.model
    def _cron_alert_overdue(self):
        for rec in self.search([("overdue", "=", True)]):
            manager = rec.category_id.manager_id or rec.user_id
            summary = f"Complaint {rec.name} should have been answered by now"
            if not rec.activity_ids.filtered(lambda a: a.summary == summary):
                rec.activity_schedule("mail.mail_activity_data_todo", user_id=manager.id, summary=summary)
