"""1.14: keep each booking's last change date before the upgrade touches the bookings.

The post-migration uses it as the sealed date of containers that were already closed, when the booking's
history does not say when it was loaded."""


def migrate(cr, version):
    cr.execute("DROP TABLE IF EXISTS ufi_mig114_booking_date")
    cr.execute("CREATE TABLE ufi_mig114_booking_date AS SELECT id, write_date FROM ufi_booking")
