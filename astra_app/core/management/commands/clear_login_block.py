from typing import override

from django.core.management.base import BaseCommand, CommandError, CommandParser

from core.auth_throttle import canonical_login_uid, clear_account_block


class Command(BaseCommand):
    help = "Lift the login block on an account that took too many wrong passwords."

    @override
    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("username", help="The account's username (an email address is resolved).")

    @override
    def handle(self, *args, **options) -> None:
        uid = canonical_login_uid(options["username"])
        if uid is None:
            raise CommandError(f"{options['username']!r} does not name an account.")
        if clear_account_block(uid, reason="admin"):
            self.stdout.write(f"Login block cleared for {uid}.")
        else:
            self.stdout.write(f"{uid} had no login block. The count of wrong passwords starts over.")
