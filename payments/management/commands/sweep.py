from django.core.management.base import BaseCommand

from payments import jobs, watch


class Command(BaseCommand):
    help = "Resolve payments whose callback has not arrived. Run every minute (systemd timer)."

    def handle(self, **options):
        counts = jobs.sweep()
        watch.beat()
        try:
            sent = watch.check_and_alert()
        except Exception as error:  # an alert problem must never stop the sweep
            self.stderr.write(f"alerts: {type(error).__name__}: {error}")
            sent = []
        if sent:
            counts["alerts_sent"] = len(sent)
        if counts:
            summary = ", ".join(f"{name}={n}" for name, n in sorted(counts.items()))
            self.stdout.write(f"sweep: {summary}")
