import datetime
import hashlib
import tempfile
from pathlib import Path
from typing import override
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from post_office.models import Email

from core.freeipa.user import FreeIPAUser
from core.models import Membership, MembershipLog
from core.sponsorship_invoices import InvoiceTerm, render_invoice_html
from core.tests.test_sponsorship_invoices import SponsorshipInvoiceTestMixin
from core.tests.utils_test_data import ensure_email_templates

GOOD_DETAILS = "Pay by ACH, Wire\nBank Info: Example Bank\nAccount Number 000111222\n"


class _AdminGroup:
    members = ["alice", "bob"]

    def member_usernames_recursive(self) -> set[str]:
        return set(self.members)


class PaymentDetailsCheckCommandTests(SponsorshipInvoiceTestMixin, TestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        ensure_email_templates()
        payment_file = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False)
        payment_file.close()
        self.path = Path(payment_file.name)
        self.addCleanup(self.path.unlink, missing_ok=True)
        self.path.write_text(GOOD_DETAILS)
        file_setting = override_settings(SPONSORSHIP_INVOICE_PAYMENT_DETAILS_FILE=str(self.path))
        file_setting.enable()
        self.addCleanup(file_setting.disable)

        users = {
            username: FreeIPAUser(username, {"uid": [username], "mail": [f"{username}@example.com"], "memberof_group": []})
            for username in _AdminGroup.members
        }
        for target, kwargs in (
            ("core.freeipa.group.FreeIPAGroup.get", {"return_value": _AdminGroup()}),
            ("core.freeipa.user.FreeIPAUser.get", {"side_effect": lambda username, **_kwargs: users.get(username)}),
        ):
            patcher = patch(target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _run(self, **options) -> None:
        call_command("sponsorship_invoice_payment_details_check", **options)

    def _alert_context(self) -> dict[str, object]:
        return self.contexts[settings.SPONSORSHIP_INVOICE_PAYMENT_DETAILS_ALERT_EMAIL_TEMPLATE_NAME][-1]

    def _alerts(self) -> list[Email]:
        return list(
            Email.objects.filter(context__template_name=settings.SPONSORSHIP_INVOICE_PAYMENT_DETAILS_ALERT_EMAIL_TEMPLATE_NAME)
        )

    def test_a_sensible_unchanged_file_raises_no_alert(self) -> None:
        self._run()
        self._run()

        self.assertEqual(self._alerts(), [])

    def test_a_changed_file_alerts_the_admins_once(self) -> None:
        self._run()
        self.path.write_text(GOOD_DETAILS.replace("000111222", "999999999"))

        self._run()
        self._run()

        [alert] = self._alerts()
        self.assertEqual(sorted(alert.to), ["alice@example.com", "bob@example.com"])
        self.assertIn("changed", " ".join(self._alert_context()["problems"]))
        self.assertEqual(self._alert_context()["path"], str(self.path))

    def test_missing_bank_details_alert_the_admins(self) -> None:
        self.path.write_text("Please pay us somehow.\nBank: Example Bank\n")

        self._run()

        [alert] = self._alerts()
        self.assertEqual(self._alert_context()["problems"], ['The file does not mention "Account Number".'])

    def test_an_unusable_file_alerts_the_admins(self) -> None:
        for configured in ("", "/nonexistent/payment-details.txt"):
            with self.subTest(configured=configured):
                Email.objects.all().delete()
                with override_settings(SPONSORSHIP_INVOICE_PAYMENT_DETAILS_FILE=configured):
                    self._run()
                [alert] = self._alerts()
                self.assertIn("SPONSORSHIP_INVOICE_PAYMENT_DETAILS_FILE", self._alert_context()["problems"][0])

    def test_dry_run_neither_alerts_nor_records_the_hash(self) -> None:
        self._run(dry_run=True)
        self.path.write_text(GOOD_DETAILS.replace("000111222", "999999999"))
        self._run(dry_run=True)

        self.assertEqual(self._alerts(), [])
        # The first real run only records a baseline.
        self._run()
        self.assertEqual(self._alerts(), [])

    def _change_file(self) -> None:
        self.path.write_text(GOOD_DETAILS.replace("000111222", "999999999"))

    def test_the_baseline_survives_a_cache_clear(self) -> None:
        self._run()
        cache.clear()
        self._change_file()

        self._run()

        self.assertEqual(len(self._alerts()), 1)

    def test_a_change_is_reported_with_the_digest_prefix(self) -> None:
        self._run()
        self._change_file()

        self._run()

        digest = hashlib.sha256(self.path.read_text().strip().encode()).hexdigest()
        self.assertIn(digest[:12], str(self._alert_context()["digest"]))

    def test_the_baseline_does_not_move_when_nobody_can_be_alerted(self) -> None:
        self._run()
        self._change_file()

        with patch("core.freeipa.group.FreeIPAGroup.get", return_value=None), self.assertRaises(CommandError):
            self._run()
        self.assertEqual(self._alerts(), [])

        self._run()
        self.assertEqual(len(self._alerts()), 1)

    def test_the_baseline_does_not_move_when_queuing_fails(self) -> None:
        self._run()
        self._change_file()

        with patch("core.templated_email.queue_composed_email", side_effect=RuntimeError("smtp down")):
            with self.assertRaises(RuntimeError):
                self._run()

        self._run()
        self.assertEqual(len(self._alerts()), 1)

    def test_no_baseline_is_silent_until_invoices_exist(self) -> None:
        self._run()
        self.assertEqual(self._alerts(), [])

    def test_no_baseline_but_issued_invoices_asks_for_confirmation_once(self) -> None:
        MembershipLog.objects.create(
            actor_username="committee",
            target_organization=self.organization,
            membership_type=self.gold,
            action=MembershipLog.Action.invoice_generated,
            invoice_number="0001-2026-000001",
        )

        self._run()
        self._run()

        [alert] = self._alerts()
        self.assertIn("no previous record", " ".join(self._alert_context()["problems"]).lower())

    def _render(self) -> str:
        membership, _ = Membership.objects.get_or_create(
            target_organization=self.organization,
            membership_type=self.gold,
            defaults={"expires_at": datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(days=30)},
        )
        return render_invoice_html(membership, InvoiceTerm.renewal)

    def test_rendering_after_a_change_alerts_even_if_the_file_is_restored_before_the_daily_run(self) -> None:
        self._run()
        self._change_file()

        self.assertIn("999999999", self._render())
        self._render()
        self.path.write_text(GOOD_DETAILS)
        self._run()

        [alert] = self._alerts()
        self.assertIn("changed", " ".join(self._alert_context()["problems"]))

    def test_a_version_alerted_before_is_alerted_again_after_the_file_was_restored_in_between(self) -> None:
        self._run()
        self._change_file()
        self._render()
        self.assertEqual(len(self._alerts()), 1)

        self.path.write_text(GOOD_DETAILS)
        self._run()
        self._change_file()
        self._render()
        self._run()

        self.assertEqual(len(self._alerts()), 2)

    def test_the_daily_check_does_not_repeat_a_render_time_alert(self) -> None:
        self._run()
        self._change_file()
        self._render()

        self._run()
        self._run()

        self.assertEqual(len(self._alerts()), 1)

    def test_a_render_with_nobody_to_alert_still_produces_the_invoice_and_the_daily_run_alerts(self) -> None:
        self._run()
        self._change_file()

        with patch("core.freeipa.group.FreeIPAGroup.get", return_value=None):
            self.assertIn("999999999", self._render())
        self.assertEqual(self._alerts(), [])

        self._run()
        self.assertEqual(len(self._alerts()), 1)

    def test_rendering_an_unchanged_file_sends_nothing(self) -> None:
        self._run()

        self._render()

        self.assertEqual(self._alerts(), [])

    def test_runs_as_part_of_the_daily_operations(self) -> None:
        with patch("core.operations.call_command") as call_mock:
            call_command("operations_daily")

        self.assertIn(
            "sponsorship_invoice_payment_details_check",
            [call.args[0] for call in call_mock.call_args_list],
        )
