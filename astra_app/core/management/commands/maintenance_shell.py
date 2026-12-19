import code
import getpass
import logging
from typing import override

from django.core.management.base import BaseCommand

from core.maintenance_shell import build_maintenance_shell_banner, build_maintenance_shell_namespace

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Open a Python console with preloaded Astra repair helpers. "
        "It is a convenience, not a privilege boundary: it runs with the full interpreter."
    )

    @override
    def handle(self, *args, **options) -> None:
        # The helpers take a self-declared actor, so record who really opened the shell.
        logger.info("maintenance_shell.start os_user=%s", getpass.getuser())
        code.interact(
            banner=build_maintenance_shell_banner(),
            local=build_maintenance_shell_namespace(),
        )
