from django.db import migrations

# Money rule 10: no payment (or the raw callback that proves it) is ever deleted.
FORWARD = """
CREATE FUNCTION smpay_refuse_delete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% rows are never deleted', TG_TABLE_NAME;
END;
$$;
CREATE TRIGGER payments_payment_no_delete BEFORE DELETE ON payments_payment
    FOR EACH ROW EXECUTE FUNCTION smpay_refuse_delete();
CREATE TRIGGER payments_rawcallback_no_delete BEFORE DELETE ON payments_rawcallback
    FOR EACH ROW EXECUTE FUNCTION smpay_refuse_delete();
"""

BACKWARD = """
DROP TRIGGER IF EXISTS payments_payment_no_delete ON payments_payment;
DROP TRIGGER IF EXISTS payments_rawcallback_no_delete ON payments_rawcallback;
DROP FUNCTION IF EXISTS smpay_refuse_delete();
"""


class Migration(migrations.Migration):

    dependencies = [
        ("payments", "0001_initial"),
    ]

    operations = [migrations.RunSQL(FORWARD, BACKWARD)]
