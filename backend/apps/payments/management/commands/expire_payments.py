from django.core.management.base import BaseCommand

from apps.payments import services


class Command(BaseCommand):
    help = "Settle checkouts that ran out of time. Safe to run every few minutes from a scheduler."

    def handle(self, *args, **options):
        count = services.expire_due_payments(limit=200)
        self.stdout.write(f"Expired {count} checkout(s).")
