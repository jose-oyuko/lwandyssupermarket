from django.db import migrations

# Money rule 10: no dispute row is ever deleted. Uses the function from payments 0002.
FORWARD = """
CREATE TRIGGER disputes_dispute_no_delete BEFORE DELETE ON disputes_dispute
    FOR EACH ROW EXECUTE FUNCTION smpay_refuse_delete();
"""
BACKWARD = "DROP TRIGGER IF EXISTS disputes_dispute_no_delete ON disputes_dispute;"


class Migration(migrations.Migration):

    dependencies = [
        ("disputes", "0001_initial"),
        ("payments", "0002_no_deletes"),
    ]

    operations = [migrations.RunSQL(FORWARD, BACKWARD)]
