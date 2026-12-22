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
    loaded_on = _loaded_dates(cr)
    for box in boxes:
        booking = box.booking_id
        closed = booking.state in ("closed", "shipped", "done")
        sealed_alone = (booking.container_count > 1 and box.loaded_count and box.loaded_count == box.car_count
                        and box.container_number and box.seal_number)
        if box.loaded_count and (closed or sealed_alone) and not box.sealed_date:
            box.sealed_date = (loaded_on.get(booking.id) or booking.etd or today) if closed else today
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
    cr.execute("DROP TABLE IF EXISTS ufi_mig114_booking_date")


def _loaded_dates(cr):
    """When each booking was loaded: the first time its history shows it moved to Loaded, else its last
    change before the upgrade (saved by the pre-migration)."""
    dates = {}
    cr.execute("SELECT to_regclass('ufi_mig114_booking_date')")
    if cr.fetchone()[0]:
        cr.execute("SELECT id, write_date FROM ufi_mig114_booking_date WHERE write_date IS NOT NULL")
        dates.update({bid: wd.date() for bid, wd in cr.fetchall()})
    cr.execute("""
        SELECT m.res_id, MIN(m.date)
          FROM mail_tracking_value t
          JOIN mail_message m ON m.id = t.mail_message_id
          JOIN ir_model_fields f ON f.id = t.field_id
         WHERE m.model = 'ufi.booking' AND f.model = 'ufi.booking' AND f.name = 'state'
           AND t.new_value_char = 'Loaded'
      GROUP BY m.res_id""")
    dates.update({bid: d.date() for bid, d in cr.fetchall()})
    return dates
