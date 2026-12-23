from django.db import migrations

# Money rule 10: audit rows are never changed or deleted, even by a bug or a stray query.
FORWARD = """
CREATE FUNCTION audit_auditlog_insert_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_auditlog is insert only';
END;
$$;
CREATE TRIGGER audit_auditlog_insert_only
    BEFORE UPDATE OR DELETE ON audit_auditlog
    FOR EACH ROW EXECUTE FUNCTION audit_auditlog_insert_only();
"""

BACKWARD = """
DROP TRIGGER IF EXISTS audit_auditlog_insert_only ON audit_auditlog;
DROP FUNCTION IF EXISTS audit_auditlog_insert_only();
"""


class Migration(migrations.Migration):

    dependencies = [
        ("audit", "0001_initial"),
    ]

    operations = [migrations.RunSQL(FORWARD, BACKWARD)]
