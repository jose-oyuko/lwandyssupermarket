from django.db import models
from django.utils import timezone


class MonitorState(models.Model):
    """Small bits of state shared between processes: the sweep's heartbeat and what was last
    alerted (so the same problem is not sent every minute)."""

    key = models.CharField(max_length=50, primary_key=True)
    value = models.TextField(blank=True)
    updated_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return self.key
