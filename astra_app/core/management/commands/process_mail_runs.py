from typing import override

from django.core.management.base import BaseCommand

from core.mail_runner import process_mail_runs


class Command(BaseCommand):
    help = "Render and queue the emails of pending bulk mail runs, resuming any a restart cut short."

    @override
    def handle(self, *args, **options) -> None:
        process_mail_runs()
