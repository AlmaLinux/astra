"""The FreeIPA admin pages when FreeIPA refuses, fails or answers oddly.

A fake service client stands in for FreeIPA, so the real wrappers run.
"""

import logging
from typing import override
from unittest.mock import patch

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from post_office.models import Email
from python_freeipa import exceptions

from core.admin.freeipa import IPAUserAdmin
from core.models import IPAFASAgreement, IPAGroup, IPAUser, Membership, MembershipLog, Organization
from core.tests.fake_freeipa_client import fake_freeipa_client
from core.tests.utils_test_data import (
    FAR_FUTURE,
    ensure_email_templates,
    ensure_membership_type,
    grant_permission,
    login_as_freeipa,
)


class _AdminTestCase(TestCase):
    @override
    @classmethod
    def setUpTestData(cls) -> None:
        # Unmanaged models have no ContentType rows until first use, which LogEntry needs.
        for model in (IPAUser, IPAGroup, IPAFASAgreement):
            ContentType.objects.get_for_model(model)

    @override
    def setUp(self) -> None:
        context = fake_freeipa_client()
        self.freeipa = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.freeipa.add_user("alice", mail=["alice@example.com"])
        self.freeipa.add_user("bob", givenname=["Bob"], sn=["Jones"], mail=["bob@example.com"])
        self.freeipa.add_group(settings.FREEIPA_ADMIN_GROUP, members=["alice"])
        login_as_freeipa(self.client, "alice")

    def _messages(self, response) -> str:
        return " ".join(str(message) for message in get_messages(response.wsgi_request))


class AdminUserDeletionTests(_AdminTestCase):
    def _delete(self, username: str):
        return self.client.post(reverse("admin:core_ipauser_delete", args=[username]), {"post": "yes"})

    def test_deleting_a_user_ends_their_memberships_and_grants(self) -> None:
        membership_type = ensure_membership_type("individual")
        self.freeipa.add_group(membership_type.group_cn, members=["bob"])
        Membership.objects.create(expires_at=FAR_FUTURE, target_username="bob", membership_type=membership_type)
        grant_permission("bob", "core.add_election")

        response = self._delete("bob")

        self.assertEqual(response.status_code, 302)
        self.assertNotIn("bob", self.freeipa.users)
        self.assertEqual(self.freeipa.groups[membership_type.group_cn]["member_user"], [])
        self.assertFalse(Membership.objects.filter(target_username="bob").exists())
        self.assertTrue(MembershipLog.objects.filter(target_username="bob", actor_username="alice").exists())

    def test_a_refused_deletion_keeps_the_account_and_says_why(self) -> None:
        for case, failures, representative, reason in (
            ("organization representative", {}, "bob", "organization representative"),
            ("FreeIPA refuses", {("user_del", "bob"): exceptions.FreeIPAError("server said no", 500)}, "", "said no"),
        ):
            with self.subTest(case=case):
                Organization.objects.all().delete()
                Organization.objects.create(name=case, representative=representative)
                self.freeipa.failures = failures

                response = self._delete("bob")

                self.assertEqual(response.status_code, 302)
                self.assertIn("bob", self.freeipa.users)
                self.assertIn(reason, self._messages(response))
                self.assertNotIn("success", self._messages(response).lower())

    def test_bulk_deletion_reports_the_account_it_could_not_delete(self) -> None:
        self.freeipa.add_user("carol")
        self.freeipa.failures = {("user_del", "bob"): exceptions.FreeIPAError("server said no", 500)}

        response = self.client.post(
            reverse("admin:core_ipauser_changelist"),
            {"action": "delete_selected", "_selected_action": ["bob", "carol"], "post": "yes"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(sorted(self.freeipa.users), ["alice", "bob"])
        self.assertIn("Successfully deleted 1 user", self._messages(response))
        self.assertIn("Failed to delete 1 object(s): bob: server said no", self._messages(response))


class AdminDisableOTPTokensTests(_AdminTestCase):
    def _post(self, username: str = "bob", **data: str):
        return self.client.post(reverse("admin:core_ipauser_disable_otp_tokens", args=[username]), data or {"post": "1"})

    def test_what_the_admin_is_told_when_the_tokens_cannot_all_be_disabled(self) -> None:
        tokens = [{"ipatokenuniqueid": ["token-1"]}, {"ipatokenuniqueid": ["token-2"]}]
        for case, rows, failures, message, disabled in (
            (
                "lookup fails",
                tokens,
                {("otptoken_find", "bob"): exceptions.FreeIPAError("lookup broke", 500)},
                "Failed to look up OTP tokens: lookup broke",
                [],
            ),
            ("none", [], {}, "No OTP tokens found for bob.", []),
            (
                "second change fails",
                tokens,
                {("otptoken_mod", "token-2"): exceptions.FreeIPAError("write broke", 500)},
                "Failed to disable OTP tokens: write broke",
                ["token-1", "token-2"],
            ),
            # FreeIPA answering with rows that name no token must not send an empty id.
            (
                "odd rows",
                ["junk", {"ipatokenuniqueid": []}, {"ipatokenuniqueid": "token-3"}],
                {},
                "Disabled 1 OTP token(s) for bob.",
                ["token-3"],
            ),
        ):
            with self.subTest(case=case):
                self.freeipa.writes.clear()
                self.freeipa.otp_tokens = {"bob": rows}
                self.freeipa.failures = failures

                response = self._post()

                self.assertEqual(response.status_code, 302)
                self.assertEqual(self._messages(response).count(message), 1, self._messages(response))
                self.assertEqual([name for _command, name in self.freeipa.written()], disabled)
                # Read the message so the next case starts clean.
                self.client.cookies.pop("messages", None)

    def test_nothing_is_disabled_without_a_confirmed_post_for_an_existing_user(self) -> None:
        self.freeipa.otp_tokens = {"bob": [{"ipatokenuniqueid": ["token-1"]}]}
        url = reverse("admin:core_ipauser_disable_otp_tokens", args=["bob"])

        self.assertEqual(self.client.get(url).status_code, 302)
        self.assertEqual(self._post(unconfirmed="1").status_code, 302)
        self.assertEqual(self._post("nobody").status_code, 403)

        self.freeipa.groups[settings.FREEIPA_ADMIN_GROUP]["member_user"] = []
        cache.clear()
        self.assertIn(reverse("admin:login"), self._post()["Location"])

        self.assertEqual(self.freeipa.writes, [])


class AdminPasswordResetTests(_AdminTestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        ensure_email_templates()

    def _post(self, username: str = "bob"):
        return self.client.post(reverse("admin:core_ipauser_send_password_reset", args=[username]), {"post": "1"})

    def test_no_mail_goes_out_without_an_address_an_account_and_a_post(self) -> None:
        url = reverse("admin:core_ipauser_send_password_reset", args=["bob"])
        self.assertEqual(self.client.get(url).status_code, 302)
        self.assertEqual(self._post("nobody").status_code, 403)

        del self.freeipa.users["bob"]["mail"]
        cache.clear()
        response = self._post()

        self.assertIn("no email address", self._messages(response))
        self.assertFalse(Email.objects.exists())

    def test_a_reset_mail_that_cannot_be_queued_is_reported(self) -> None:
        with self.settings(PASSWORD_RESET_EMAIL_TEMPLATE_NAME="no-such-template"):
            response = self._post()

        self.assertIn("Failed to send password reset email", self._messages(response))
        self.assertFalse(Email.objects.exists())


class AdminUserSaveTests(_AdminTestCase):
    PASSWORD = "Sup3r-Secret-Passw0rd"

    def _add(self):
        return self.client.post(
            reverse("admin:core_ipauser_add"),
            {
                "username": "carol",
                "first_name": "Carol",
                "last_name": "King",
                "email": "carol@example.com",
                "is_active": "on",
                "password": self.PASSWORD,
            },
        )

    def _change(self, username: str = "bob", **data: object):
        return self.client.post(
            reverse("admin:core_ipauser_change", args=[username]),
            {"first_name": "Bob", "last_name": "Jones", "email": "bob@example.com", "is_active": "on", **data},
        )

    def test_add_user_creates_the_account(self) -> None:
        response = self._add()

        self.assertEqual(response.status_code, 302)
        [(command, username, options)] = [write for write in self.freeipa.writes if write[0] == "user_add"]
        self.assertEqual((command, username, options["o_userpassword"]), ("user_add", "carol", self.PASSWORD))

    def test_a_refused_new_account_never_leaks_the_password(self) -> None:
        self.freeipa.failures = {("user_add", "carol"): exceptions.DuplicateEntry("user already exists", 4002)}

        with self.assertLogs("core", level="DEBUG") as logs:
            response = self._add()

        self.assertNotIn("carol", self.freeipa.users)
        self.assertIn("user already exists", self._messages(response))
        self.assertNotIn(self.PASSWORD, self._messages(response))
        # Formatted, so tracebacks are searched too.
        logged = "\n".join(logging.Formatter().format(record) for record in logs.records)
        self.assertNotIn(self.PASSWORD, logged)

    def test_attributes_the_server_does_not_allow_are_named_in_a_warning(self) -> None:
        def user_mod(username: str, **options: object) -> dict[str, object]:
            if any(item.startswith("fasLocale=") for item in options.get("o_setattr", [])):
                raise exceptions.ValidationError("attribute 'fasLocale' not allowed", 3009)
            return {"result": {}}

        self.freeipa.user_mod = user_mod

        response = self._change(fasLocale="en-US", fasTimezone="Europe/Madrid")

        self.assertEqual(response.status_code, 302)
        self.assertIn("Saved, but 'Locale' is not editable on this FreeIPA server.", self._messages(response))
        self.assertIn("FAS attributes updated in FreeIPA.", self._messages(response))

    def test_a_user_is_not_added_to_a_group_whose_agreement_they_have_not_signed(self) -> None:
        self.freeipa.add_group("packagers")
        self.freeipa.add_agreement("coc", groups=["packagers"])

        response = self._change(groups=["packagers"])

        self.assertEqual(self.freeipa.groups["packagers"]["member_user"], [])
        self.assertIn("until they have signed: coc", self._messages(response))

    def test_a_user_deleted_while_their_change_is_saved_is_not_written(self) -> None:
        save_model = IPAUserAdmin.save_model

        def delete_then_save(admin, request, obj, form, change):
            # Deleted elsewhere after the form was validated.
            del self.freeipa.users["bob"]
            save_model(admin, request, obj, form, change)

        with patch.object(IPAUserAdmin, "save_model", delete_then_save):
            response = self._change(first_name="Robert")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.freeipa.writes, [])

    def test_the_change_page_of_a_user_freeipa_cannot_read_goes_back_to_the_list(self) -> None:
        self.freeipa.failures = {("user_show", "bob"): exceptions.FreeIPAError("lookup broke", 500)}

        response = self.client.get(reverse("admin:core_ipauser_change", args=["bob"]))

        self.assertRedirects(response, reverse("admin:core_ipauser_changelist"), fetch_redirect_response=False)
        self.assertIn("lookup broke", self._messages(response))
