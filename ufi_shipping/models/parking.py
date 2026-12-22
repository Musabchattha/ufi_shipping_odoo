"""3. Parking Management: cars and containers in the yard, with inspections and repairs on the parked car."""
from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError

CONDITIONS = [("not_inspected", "Not Inspected"), ("failed", "Failed"), ("in_repair", "In Repair"),
              ("passed", "Passed")]


class UfiInspectionFault(models.Model):
    """One fault found at an inspection. A repair started from the inspection lists the same faults."""
    _name = "ufi.inspection.fault"
    _description = "Inspection fault"
    _order = "inspection_id, sequence, id"

    inspection_id = fields.Many2one("ufi.inspection", required=True, ondelete="cascade", index=True)
    sequence = fields.Integer(default=10)
    name = fields.Char("Fault", required=True)
    repair_id = fields.Many2one("ufi.repair", "Repair", index=True, ondelete="set null")
    fixed = fields.Boolean("Fixed")


class UfiInspectionFaults(models.Model):
    _inherit = "ufi.inspection"

    fault_ids = fields.One2many("ufi.inspection.fault", "inspection_id", "Faults")

    def action_send_to_repair(self):
        """The repair starts with the faults of this inspection, so nobody types them again (3.10)."""
        self.ensure_one()
        open_repair = self.repair_ids.filtered(lambda r: r.state in ("draft", "in_progress"))[:1]
        if open_repair:
            return self._form("ufi.repair", open_repair.id, "Repair job")
        faults = self.fault_ids.filtered(lambda f: not f.fixed)
        name = ", ".join(faults.mapped("name")) or (self.notes or "Fix the faults found at inspection")
        repair = self.env["ufi.repair"].create({
            "vehicle_id": self.vehicle_id.id, "inspection_id": self.id, "name": name.strip()[:120]})
        faults.write({"repair_id": repair.id})
        return self._form("ufi.repair", repair.id, "Repair job")


class UfiRepairFaults(models.Model):
    _inherit = "ufi.repair"

    fault_ids = fields.One2many("ufi.inspection.fault", "repair_id", "Work, copied from the faults")
    work_done = fields.Text("Work done")


class UfiVehicleParking(models.Model):
    _inherit = "ufi.vehicle"

    condition = fields.Selection(CONDITIONS, "Condition", compute="_compute_condition", store=True, index=True)
    last_inspection_id = fields.Many2one("ufi.inspection", compute="_compute_parking_view", compute_sudo=True)
    open_repair_id = fields.Many2one("ufi.repair", compute="_compute_parking_view", compute_sudo=True)
    parking_days = fields.Integer("Parking days", compute="_compute_parking_view", compute_sudo=True)
    papers_status = fields.Char("Documents", compute="_compute_parking_view", compute_sudo=True)
    papers_ok = fields.Boolean(compute="_compute_parking_view", compute_sudo=True)
    history_html = fields.Html("History", compute="_compute_parking_view", sanitize=False, compute_sudo=True)
    inspection_box_html = fields.Html(compute="_compute_parking_view", sanitize=False, compute_sudo=True)
    repair_box_html = fields.Html(compute="_compute_parking_view", sanitize=False, compute_sudo=True)
    shipping_label = fields.Char("Shipping", compute="_compute_parking_view", compute_sudo=True)

    @api.depends("inspection_result", "repair_open")
    def _compute_condition(self):
        for rec in self:
            if rec.repair_open:
                rec.condition = "in_repair"
            elif rec.inspection_result in ("passed", "failed"):
                rec.condition = rec.inspection_result
            else:
                rec.condition = "not_inspected"

    @api.depends("inspection_result", "repair_open", "repair_ids.state", "repair_ids.fault_ids.fixed",
                 "inspection_ids.result", "inspection_ids.fault_ids", "current_stay_id.slot", "loaded",
                 "export_papers_ready", "booking_id", "destination_port_id")
    def _compute_parking_view(self):
        for rec in self:
            inspections = self.env["ufi.inspection"].search([("vehicle_id", "=", rec.id or 0)], order="date, id")
            repairs = self.env["ufi.repair"].search([("vehicle_id", "=", rec.id or 0)], order="id")
            rec.last_inspection_id = inspections.filtered(lambda i: i.result != "pending")[-1:] or inspections[-1:]
            rec.open_repair_id = repairs.filtered(lambda r: r.state in ("draft", "in_progress"))[-1:]
            rec.parking_days = rec.current_stay_id.days_parked if rec.current_stay_id else 0
            rec.inspection_box_html = rec._inspection_box(rec.last_inspection_id)
            rec.repair_box_html = rec._repair_box(rec.open_repair_id or repairs.filtered(
                lambda r: r.state == "done")[-1:])
            missing = []
            if not rec.export_papers_ready:
                missing.append("Export certificate missing")
            rec.papers_ok = not missing
            rec.papers_status = ", ".join(missing) or "Complete"
            if rec.booking_id:
                rec.shipping_label = rec.booking_id.destination_country_id.name or rec.booking_id.pod_id.name
            elif rec.destination_port_id:
                rec.shipping_label = rec.destination_port_id.country_id.name or rec.destination_port_id.name
            else:
                rec.shipping_label = "Parking only"
            events = []
            stays = self.env["ufi.yard.stay"].search([("vehicle_id", "=", rec.id or 0),
                                                      ("state", "in", ("in", "out"))])
            for stay in stays:
                where = f", position {stay.slot}" if stay.slot else ""
                events.append((stay.checkin_date.date(), f"Car arrived at {stay.yard_id.name}{where}", "", ""))
                if stay.checkout_date:
                    events.append((stay.checkout_date.date(), f"Car left the yard after {stay.days_parked} days",
                                   "", ""))
            for ins in inspections:
                label = dict(ins._fields["result"].selection)[ins.result]
                tone = {"passed": "success", "failed": "danger"}.get(ins.result, "secondary")
                faults = ", ".join(ins.fault_ids.mapped("name"))
                events.append((ins.date, f"Inspection {ins.attempt}" + (f": {faults}" if faults else ""),
                               label, tone))
            for rep in repairs:
                label = dict(rep._fields["state"].selection)[rep.state]
                tone = {"done": "success", "cancel": "secondary"}.get(rep.state, "warning")
                who = f" by {rep.workshop_id.name}" if rep.workshop_id else ""
                events.append((rep.create_date.date(), f"Repair: {rep.name}{who}", label, tone))
            if rec.loaded and rec.container_id:
                events.append((rec.write_date.date(), f"Loaded into {rec.container_id.name}", "", ""))
            events.sort(key=lambda e: e[0] or fields.Date.today())
            rows = Markup("").join(
                Markup("<tr><td>%s</td><td>%s</td><td>%s</td></tr>") % (
                    d.strftime("%d %b") if d else "", what,
                    Markup("<span class='badge rounded-pill text-bg-%s'>%s</span>") % (tone, label) if label else "")
                for d, what, label, tone in events)
            rec.history_html = Markup(
                "<table class='table table-sm o_ufi_proc_table mb-0'><thead><tr><th>Date</th><th>What</th>"
                "<th>Result</th></tr></thead><tbody>%s</tbody></table>") % rows if events else False

    def _inspection_box(self, ins):
        if not ins:
            return Markup("<div class='o_ufi_pbox_title'>Inspection</div><p class='text-muted mb-0'>"
                          "Not inspected yet.</p>")
        label = dict(ins._fields["result"].selection)[ins.result]
        tone = {"passed": "success", "failed": "danger"}.get(ins.result, "secondary")
        faults = Markup("").join(Markup("<li>%s</li>") % f.name for f in ins.fault_ids)
        return Markup(
            "<div class='o_ufi_pbox_title'>Inspection %s: %s</div>"
            "<div class='row'><div class='col-6'><div class='text-muted'>Date</div><div class='fw-bold'>%s</div></div>"
            "<div class='col-6'><div class='text-muted'>Result</div><span class='badge rounded-pill text-bg-%s'>%s"
            "</span></div></div>%s") % (
            ins.attempt, label, ins.date.strftime("%d %b %Y") if ins.date else "-", tone, label,
            Markup("<div class='text-muted mt-2'>Faults</div><ol class='mb-0'>%s</ol>") % faults if faults
            else (Markup("<div class='text-muted mt-2'>%s</div>") % ins.notes if ins.notes else ""))

    def _repair_box(self, rep):
        if not rep:
            return Markup("<div class='o_ufi_pbox_title'>Repair</div><p class='text-muted mb-0'>No repair.</p>")
        work = Markup("").join(
            Markup("<li>%s %s</li>") % (Markup("&#9745;") if f.fixed else Markup("&#9744;"), f.name)
            for f in rep.fault_ids)
        state = dict(rep._fields["state"].selection)[rep.state]
        return Markup(
            "<div class='o_ufi_pbox_title'>Repair: %s</div>"
            "<div class='row'><div class='col-6'><div class='text-muted'>Repaired by</div><div class='fw-bold'>%s</div>"
            "</div><div class='col-6'><div class='text-muted'>Cost</div><div class='fw-bold'>%s</div></div></div>"
            "%s") % (
            state, rep.workshop_id.name or "-", f"{rep.expected_cost:,.0f}" if rep.expected_cost else "-",
            Markup("<div class='text-muted mt-2'>Work, copied from the faults</div><ul class='list-unstyled mb-0'>"
                   "%s</ul>") % work if work else Markup("<div class='mt-2'>%s</div>") % rep.name)

    def action_new_inspection(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "res_model": "ufi.inspection", "view_mode": "form",
                "views": [[False, "form"]], "name": "Inspection",
                "context": {"default_vehicle_id": self.id}}

    def action_parking_send_to_repair(self):
        self.ensure_one()
        if not self.last_inspection_id or self.last_inspection_id.result != "failed":
            raise UserError("Only a car that failed its last inspection is sent to repair from here.")
        return self.last_inspection_id.action_send_to_repair()

    def action_parking_finish_repair(self):
        self.ensure_one()
        repair = self.open_repair_id
        if not repair:
            raise UserError("This car has no open repair.")
        repair.action_done()
        return True

    def action_parking_reinspect(self):
        self.ensure_one()
        if not self.last_inspection_id or self.last_inspection_id.result != "failed":
            raise UserError("Only a car that failed its last inspection is inspected again.")
        return self.last_inspection_id.action_reinspect()

    def action_open_parking_view(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "res_model": "ufi.vehicle", "res_id": self.id,
                "view_mode": "form", "name": self.chassis_number,
                "views": [[self.env.ref("ufi_shipping.ufi_vehicle_view_form_parking").id, "form"]]}
