import datetime
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase, override_settings
from django.utils import timezone
from post_office.mail import get_queued
from post_office.models import PRIORITY, Email

from core.templated_email import queue_composed_email


def _queue(*, to: str, **kwargs: object) -> Email:
    return queue_composed_email(
        recipients=[to],
        sender="noreply@example.com",
        subject_source="Hello",
        text_source="Hi",
        html_source="<p>Hi</p>",
        context={},
        **kwargs,
    )


class QueuePriorityTests(TestCase):
    # The dev environment's default is 'now', which would deliver on the spot.
    @override_settings(POST_OFFICE={**settings.POST_OFFICE, "DEFAULT_PRIORITY": "medium"})
    def test_priority_is_stored_and_defaults_to_the_configured_one(self) -> None:
        high = _queue(to="high@example.com", priority="high")
        low = _queue(to="low@example.com", priority="low")
        default = _queue(to="default@example.com")

        self.assertEqual(
            [high.priority, low.priority, default.priority],
            [PRIORITY.high, PRIORITY.low, PRIORITY.medium],
        )

    def test_expires_at_is_stored(self) -> None:
        expires_at = timezone.now() + datetime.timedelta(hours=1)

        self.assertEqual(_queue(to="a@example.com", expires_at=expires_at).expires_at, expires_at)

    @override_settings(DEBUG=True, POST_OFFICE={"DEFAULT_PRIORITY": "now", "BACKENDS": {}})
    def test_debug_keeps_immediate_delivery_whatever_the_caller_asks(self) -> None:
        with patch("post_office.models.Email.dispatch"):
            email = _queue(to="dev@example.com", priority="low")

        self.assertEqual(email.priority, PRIORITY.now)

    def test_high_priority_goes_first_and_equal_priorities_are_first_in_first_out(self) -> None:
        first = _queue(to="first@example.com", priority="low")
        second = _queue(to="second@example.com", priority="low")
        reset = _queue(to="reset@example.com", priority="high")
        # Insertion order is the heap order Postgres returns on a tie, so move the
        # first mail's creation time later: only an explicit tie-break gets this right.
        Email.objects.filter(pk=first.pk).update(created=timezone.now() + datetime.timedelta(seconds=5))

        self.assertEqual([email.pk for email in get_queued()], [reset.pk, second.pk, first.pk])
