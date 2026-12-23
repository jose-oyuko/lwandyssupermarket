from django.db import DatabaseError, transaction
from django.test import TestCase

from audit.models import AuditLog
from audit.service import record


class InsertOnlyTests(TestCase):
    def setUp(self):
        self.row = record("test_action", after={"n": 1})

    def test_model_refuses_changes_and_deletes(self):
        self.row.action = "changed"
        with self.assertRaises(PermissionError):
            self.row.save()
        with self.assertRaises(PermissionError):
            self.row.delete()

    def test_database_refuses_bulk_update_and_delete(self):
        with self.assertRaises(DatabaseError), transaction.atomic():
            AuditLog.objects.filter(pk=self.row.pk).update(action="changed")
        with self.assertRaises(DatabaseError), transaction.atomic():
            AuditLog.objects.filter(pk=self.row.pk).delete()
        self.assertEqual(AuditLog.objects.get(pk=self.row.pk).action, "test_action")
