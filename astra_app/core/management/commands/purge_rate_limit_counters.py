import logging
from typing import override

from django.core.management.base import BaseCommand
from django.utils import timezone

from core.models import RateLimitCounter

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Delete rate-limit counters and single-use markers whose window has ended."

    @override
    def handle(self, *args, **options) -> None:
        # Most keys are never hit again, so nothing else removes them.
        deleted, _ = RateLimitCounter.objects.filter(window_ends__lte=timezone.now()).delete()
        logger.info("purge_rate_limit_counters: deleted %s expired row(s)", deleted)
