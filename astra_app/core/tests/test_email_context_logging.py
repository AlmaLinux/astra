from unittest.mock import patch

from django.test import SimpleTestCase

from core.freeipa.user import FreeIPAUser
from core.models import Organization


class UserEmailContextLoggingTests(SimpleTestCase):
    def test_user_email_context_logs_warning_on_freeipa_degradation(self) -> None:
        from core.email_context import user_email_context

        with (
            patch("core.email_context.FreeIPAUser.get", side_effect=RuntimeError("down")),
            patch("core.email_context.logger.warning") as warning_mock,
        ):
            context = user_email_context(username="alice")

        self.assertEqual(
            context,
            {
                "username": "alice",
                "first_name": "",
                "last_name": "",
                "full_name": "alice",
                "email": "",
            },
        )
        warning_mock.assert_called_once()

        _args, kwargs = warning_mock.call_args
        extra = kwargs.get("extra") or {}

        self.assertEqual(extra.get("event"), "astra.email.context.degraded")
        self.assertEqual(extra.get("component"), "email")
        self.assertEqual(extra.get("outcome"), "warning")
        self.assertEqual(extra.get("template_name"), "unknown")
        self.assertEqual(extra.get("reason_code"), "RuntimeError")
        self.assertEqual(extra.get("freeipa_operation"), "FreeIPAUser.get")
        self.assertEqual(extra.get("correlation_id"), "email_context.user_email_context")

    def test_organization_sponsor_email_context_uses_delivery_safe_lookup(self) -> None:
        from core.email_context import organization_sponsor_email_context

        organization = Organization(name="Example Org", representative="alice")
        representative = FreeIPAUser("alice", {"uid": ["alice"]})

        with patch("core.email_context.FreeIPAUser.get", return_value=representative) as get_mock:
            organization_sponsor_email_context(organization=organization)

        get_mock.assert_called_once_with("alice", respect_privacy=False)


class FormatEmailDatetimeTests(SimpleTestCase):
    def test_shows_the_moment_in_the_recipient_timezone_falling_back_to_utc(self) -> None:
        import datetime

        from core.email_context import format_email_datetime

        moment = datetime.datetime(2026, 3, 6, 13, 0, tzinfo=datetime.UTC)
        self.assertEqual(format_email_datetime(moment, "Europe/Madrid"), "Mar 06, 2026 14:00 (Europe/Madrid)")
        for unknown in (None, "", "Not/AZone"):
            with self.subTest(tz_name=unknown):
                self.assertEqual(format_email_datetime(moment, unknown), "Mar 06, 2026 13:00 (UTC)")
        self.assertEqual(format_email_datetime(None, "Europe/Madrid"), "")
