from django.core.management.base import BaseCommand

from payments import jobs


class Command(BaseCommand):
    help = "Resolve payments whose callback has not arrived. Run every minute (systemd timer)."

    def handle(self, **options):
        counts = jobs.sweep()
        if counts:
            summary = ", ".join(f"{name}={n}" for name, n in sorted(counts.items()))
            self.stdout.write(f"sweep: {summary}")
