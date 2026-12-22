"""1.14: separate processes. Existing bookings keep their data; containers already in the yard get their
vanning record, and containers that are already loaded and closed count as sealed."""
from odoo import SUPERUSER_ID, api, fields


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {"ufi_no_auto_confirm": True, "tracking_disable": True})
    cr.execute("UPDATE ufi_booking SET booked_by_id = create_uid WHERE booked_by_id IS NULL")
    Vanning = env["ufi.vanning"]
    boxes = env["ufi.booking.container"].search([
        ("booking_id.booking_type", "=", "container"), ("booking_id.state", "!=", "cancel")])
    today = fields.Date.today()
    for box in boxes:
        booking = box.booking_id
        closed = booking.state in ("closed", "shipped", "done")
        sealed_alone = (booking.container_count > 1 and box.loaded_count and box.loaded_count == box.car_count
                        and box.container_number and box.seal_number)
        if box.loaded_count and (closed or sealed_alone) and not box.sealed_date:
            box.sealed_date = (booking.write_date or fields.Datetime.now()).date() if closed else today
        if box.vanning_ids:
            continue
        if box.sealed_date:
            state = "done"
        elif box.loaded_count:
            state = "loading"
        elif box.empty_in_date and booking.state in ("open", "vanning"):
            state = "waiting"
        else:
            continue
        Vanning.create({"container_id": box.id, "state": state})
