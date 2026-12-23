from collections.abc import Iterator
from unittest.mock import patch

import requests
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse

from core.disposable_email import is_disposable_email
from core.forms_registration import RegistrationForm
from core.forms_selfservice import EmailsForm
from core.freeipa.user import FreeIPAUser
from core.models import DisposableEmailDomain, EmailAddressRule
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users

Action = EmailAddressRule.Action


def _list_domains(*domains: str) -> None:
    DisposableEmailDomain.objects.bulk_create(DisposableEmailDomain(domain=domain) for domain in domains)


def _add_rule(value: str, action: EmailAddressRule.Action) -> EmailAddressRule:
    rule = EmailAddressRule(value=value, action=action)
    rule.full_clean()
    rule.save()
    return rule


class IsDisposableEmailTests(TestCase):
    def test_listed_domain_covers_its_subdomains_only(self) -> None:
        _list_domains("trash.example")

        for email, expected in (
            ("jo@trash.example", True),
            ("jo@TRASH.example", True),
            ("jo@a.b.trash.example", True),
            ("jo@nottrash.example", False),
            ("jo@trash.example.com", False),
        ):
            with self.subTest(email=email):
                self.assertIs(is_disposable_email(email), expected)

    def test_unicode_spelling_of_a_listed_domain_is_caught(self) -> None:
        # Mail to a full-width spelling is delivered to the ASCII domain.
        _list_domains("trash.example", "xn--mll-hoa.example")

        self.assertTrue(is_disposable_email("jo@ｔｒａｓｈ.example"))
        self.assertTrue(is_disposable_email("jo@müll.example"))

    def test_unencodable_domain_is_rejected_as_invalid(self) -> None:
        with self.assertRaises(ValidationError):
            is_disposable_email(f"jo@{'ü' * 63}.example")

    def test_most_specific_rule_wins(self) -> None:
        _list_domains("listed.example")
        _add_rule("listed.example", Action.allow)
        _add_rule("bad.listed.example", Action.block)
        _add_rule("vip@bad.listed.example", Action.allow)
        _add_rule("troll@fine.example", Action.block)

        for email, expected in (
            ("jo@listed.example", False),
            ("jo@sub.listed.example", False),
            ("jo@bad.listed.example", True),
            ("jo@x.bad.listed.example", True),
            ("VIP@bad.listed.example", False),
            ("troll@fine.example", True),
            ("jo@fine.example", False),
        ):
            with self.subTest(email=email):
                self.assertIs(is_disposable_email(email), expected)


class DisposableEmailFormTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        _list_domains("trash.example")

    def _registration_form(self, email: str) -> RegistrationForm:
        return RegistrationForm(
            {
                "username": "alice-smith",
                "first_name": "Alice",
                "last_name": "User",
                "email": email,
                "over_16": "on",
            }
        )

    def test_registration_refuses_disposable_address(self) -> None:
        with self.assertLogs("core.disposable_email", level="INFO") as logs:
            form = self._registration_form("secret.person@trash.example")
            self.assertEqual(list(form.errors), ["email"])

        self.assertIn("trash.example", logs.output[0])
        self.assertNotIn("secret.person", logs.output[0])
        self.assertTrue(self._registration_form("alice@example.com").is_valid())

    @override_settings(REGISTRATION_OPEN=True)
    def test_refused_registration_never_reaches_freeipa(self) -> None:
        with patch("core.views_registration.FreeIPAUser.get_client", autospec=True) as get_client:
            response = self.client.post(
                reverse("api-register"),
                {
                    "username": "alice-smith",
                    "first_name": "Alice",
                    "last_name": "User",
                    "email": "alice@trash.example",
                    "over_16": "on",
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "Disposable", status_code=400)
        get_client.assert_not_called()

    def test_profile_refuses_new_disposable_addresses(self) -> None:
        for field in ("mail", "fasRHBZEmail"):
            with self.subTest(field=field):
                data = {"mail": "old@example.com", "fasRHBZEmail": "", field: "new@trash.example"}
                form = EmailsForm(data, initial={"mail": "old@example.com", "fasRHBZEmail": ""})
                self.assertEqual(list(form.errors), [field])

    def test_profile_keeps_addresses_already_on_the_account(self) -> None:
        initial = {"mail": "Old@trash.example", "fasRHBZEmail": "bugs@trash.example"}

        form = EmailsForm({"mail": "old@trash.example", "fasRHBZEmail": "bugs@trash.example"}, initial=initial)
        self.assertTrue(form.is_valid(), form.errors)

        form = EmailsForm({"mail": "new@example.com", "fasRHBZEmail": "bugs@trash.example"}, initial=initial)
        self.assertTrue(form.is_valid(), form.errors)


class _ListResponse:
    def __init__(self, body: str, status_code: int = 200) -> None:
        self.body = body.encode()
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def iter_content(self, chunk_size: int = 1) -> Iterator[bytes]:
        for start in range(0, len(self.body), chunk_size):
            yield self.body[start : start + chunk_size]

    def __enter__(self) -> _ListResponse:
        return self

    def __exit__(self, *args: object) -> None:
        pass


@override_settings(DISPOSABLE_EMAIL_DOMAINS_URL="https://lists.example/domains.txt")
class DisposableEmailRefreshTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        _list_domains("a.example", "b.example", "c.example", "d.example")

    def _refresh(self, body: str, *args: str, status_code: int = 200) -> None:
        with patch("core.disposable_email.requests.get", return_value=_ListResponse(body, status_code)):
            call_command("disposable_email_domains_refresh", *args)

    def _domains(self) -> set[str]:
        return set(DisposableEmailDomain.objects.values_list("domain", flat=True))

    def test_refresh_replaces_the_list_and_leaves_rules_alone(self) -> None:
        _add_rule("a.example", Action.allow)
        rules = set(EmailAddressRule.objects.values_list("value", "action"))

        self._refresh("# comment\nb.example\n\nC.example\r\nnew.example\n")

        self.assertEqual(self._domains(), {"b.example", "c.example", "new.example"})
        self.assertEqual(set(EmailAddressRule.objects.values_list("value", "action")), rules)

    def test_first_refresh_fills_an_empty_list(self) -> None:
        DisposableEmailDomain.objects.all().delete()
        self._refresh("one.example\n")
        self.assertEqual(self._domains(), {"one.example"})

    def test_dry_run_changes_nothing(self) -> None:
        self._refresh("a.example\nb.example\nnew.example\n", "--dry-run")
        self.assertEqual(self._domains(), {"a.example", "b.example", "c.example", "d.example"})

    @override_settings(DISPOSABLE_EMAIL_PROTECTED_DOMAINS=[])
    def test_refresh_without_protected_domains_warns(self) -> None:
        with self.assertLogs("core.disposable_email", level="WARNING") as logs:
            self._refresh("a.example\nb.example\n")
        self.assertIn("DISPOSABLE_EMAIL_PROTECTED_DOMAINS", logs.output[0])
        self.assertEqual(self._domains(), {"a.example", "b.example"})

    @override_settings(DISPOSABLE_EMAIL_PROTECTED_DOMAINS=["Major.example"])
    def test_bad_download_keeps_the_previous_list(self) -> None:
        before = self._domains()
        good = "a.example\nb.example\nc.example\n"
        for reason, body, status_code in (
            ("empty", "", 200),
            ("http error", good, 503),
            ("not a domain list", f"{good}<html>\n", 200),
            ("shrunk by more than half", "a.example\n", 200),
            ("protected domain", f"{good}major.example\n", 200),
        ):
            with self.subTest(reason=reason), self.assertRaises(CommandError):
                self._refresh(body, status_code=status_code)
            self.assertEqual(self._domains(), before)

    def test_oversized_download_keeps_the_previous_list(self) -> None:
        before = self._domains()
        with patch("core.disposable_email._MAX_LIST_BYTES", 25), self.assertRaises(CommandError):
            # Cut at the limit, this would still read as a valid list.
            self._refresh("a.example\nb.example\nc.example\nd.example\n")
        self.assertEqual(self._domains(), before)

    @override_settings(DISPOSABLE_EMAIL_DOMAINS_URL="")
    def test_refresh_without_a_url_fails_by_name(self) -> None:
        with (
            patch("core.disposable_email.requests.get", return_value=_ListResponse("a.example\nb.example\n")) as get,
            self.assertRaisesMessage(CommandError, "DISPOSABLE_EMAIL_DOMAINS_URL"),
        ):
            call_command("disposable_email_domains_refresh")
        get.assert_not_called()

    def test_network_failure_keeps_the_previous_list(self) -> None:
        before = self._domains()
        with (
            patch("core.disposable_email.requests.get", side_effect=requests.ConnectionError("down")),
            self.assertRaises(CommandError),
        ):
            call_command("disposable_email_domains_refresh")
        self.assertEqual(self._domains(), before)


class EmailAddressRuleAdminTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        login_as_freeipa(self.client, "alice")
        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        users_patch = patch_freeipa_users(admin_user)
        users_patch.__enter__()
        self.addCleanup(users_patch.__exit__, None, None, None)

    def _add(self, value: str) -> int:
        return self.client.post(
            reverse("admin:core_emailaddressrule_add"), {"value": value, "action": "allow", "note": "", "_save": "Save"}
        ).status_code

    def test_admin_can_allow_domains_and_addresses(self) -> None:
        _add_rule("alias.example", Action.block)
        for value, stored in (
            (" Partner.Example ", "partner.example"),
            ("@other.example", "other.example"),
            ("Jo@Alias.Example", "jo@alias.example"),
            ("müll.example", "xn--mll-hoa.example"),
        ):
            with self.subTest(value=value):
                self.assertEqual(self._add(value), 302)
                self.assertTrue(EmailAddressRule.objects.filter(value=stored, action=Action.allow).exists())
        self.assertFalse(is_disposable_email("jo@alias.example"))
        self.assertTrue(is_disposable_email("sam@alias.example"))

    def test_admin_refuses_invalid_and_duplicate_values(self) -> None:
        # One value can't be both allowed and blocked.
        _add_rule("alias.example", Action.block)
        before = EmailAddressRule.objects.count()
        for value in ("not a domain", "com", "jo@", "@", "a@b@c.example", "ALIAS.example"):
            with self.subTest(value=value):
                self.assertEqual(self._add(value), 200)
        self.assertEqual(EmailAddressRule.objects.count(), before)

    def test_downloaded_list_is_searchable_but_read_only(self) -> None:
        _list_domains("trash.example", "other.example")
        response = self.client.get(reverse("admin:core_disposableemaildomain_changelist"), {"q": "trash"})
        self.assertContains(response, "trash.example")
        self.assertNotContains(response, "other.example")
        self.assertEqual(self.client.get(reverse("admin:core_disposableemaildomain_add")).status_code, 403)
