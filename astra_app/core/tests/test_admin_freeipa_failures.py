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
from django.db import DatabaseError
from django.http import HttpResponse
from django.test import TestCase
from django.urls import reverse
from post_office.models import Email
from python_freeipa import exceptions

from core.admin.freeipa import IPAFASAgreementAdmin, IPAGroupAdmin, IPAUserAdmin
from core.freeipa.agreement import FreeIPAFASAgreement
from core.freeipa.user import FreeIPAUser
from core.models import (
    FreeIPAPermissionGrant,
    IPAFASAgreement,
    IPAGroup,
    IPAUser,
    Membership,
    MembershipLog,
    Organization,
)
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

    def test_the_delete_question_lists_what_goes_with_the_person(self) -> None:
        self.freeipa.add_user("carol")
        membership_type = ensure_membership_type("individual")
        membership = Membership.objects.create(
            expires_at=FAR_FUTURE, target_username="bob", membership_type=membership_type
        )
        grant = grant_permission("bob", "astra.add_election")
        # Granted to a group of the same name: stays.
        FreeIPAPermissionGrant.objects.create(
            permission="astra.view_membership", principal_type="group", principal_name="bob"
        )

        def questions(username: str) -> dict[str, HttpResponse]:
            return {
                "one": self.client.get(reverse("admin:core_ipauser_delete", args=[username])),
                "selected": self.client.post(
                    reverse("admin:core_ipauser_changelist"),
                    {"action": "delete_selected", "_selected_action": [username]},
                ),
            }

        for case, response in questions("bob").items():
            with self.subTest(person="with both", case=case):
                self.assertEqual(
                    dict(response.context["model_count"]),
                    {"users": 1, "memberships": 1, "Permission Grants": 1},
                )
                self.assertContains(response, reverse("admin:core_membership_change", args=[membership.pk]))
                self.assertContains(response, reverse("admin:core_freeipapermissiongrant_change", args=[grant.pk]))
                self.assertContains(response, "membership audit log")
        for case, response in questions("carol").items():
            with self.subTest(person="with neither", case=case):
                self.assertEqual(dict(response.context["model_count"]), {"users": 1})
        self.assertIn("bob", self.freeipa.users)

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


    def test_a_deletion_that_cannot_be_written_to_the_admin_log_is_still_reported_as_done(self) -> None:
        with patch(
            "django.contrib.admin.ModelAdmin.log_deletions", side_effect=DatabaseError("log table gone"),
        ) as log_deletions:
            response = self.client.post(
                reverse("admin:core_ipauser_changelist"),
                {"action": "delete_selected", "_selected_action": ["bob"], "post": "yes"},
            )

        log_deletions.assert_called_once()
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("bob", self.freeipa.users)
        self.assertIn("Successfully deleted 1 user", self._messages(response))

    def test_old_auth_urls_lead_to_the_freeipa_lists(self) -> None:
        for path, changelist in (
            ("/admin/auth/user/", "admin:core_ipauser_changelist"),
            ("/admin/auth/group/", "admin:core_ipagroup_changelist"),
        ):
            with self.subTest(path):
                response = self.client.get(path)

                self.assertRedirects(response, reverse(changelist), fetch_redirect_response=False)

    def test_the_change_page_of_a_group_freeipa_does_not_have_says_so(self) -> None:
        response = self.client.get(reverse("admin:core_ipagroup_change", args=["no-such-group"]))

        self.assertEqual(response.status_code, 302)
        self.assertIn("Perhaps it was deleted", self._messages(response))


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


class AdminGroupTests(_AdminTestCase):
    def _post(self, cn: str, **data: object):
        return self.client.post(reverse("admin:core_ipagroup_change", args=[cn]), data)

    def test_a_fas_group_the_server_did_not_make_one_is_reported(self) -> None:
        response = self.client.post(reverse("admin:core_ipagroup_add"), {"cn": "sig-new", "fas_group": "on"})

        self.assertIn("did not create a fasGroup", self._messages(response))

    def test_a_group_deleted_while_it_is_saved_is_not_written(self) -> None:
        self.freeipa.add_group("sig", members=["bob"])
        save_model = IPAGroupAdmin.save_model

        def delete_then_save(admin, request, obj, form, change):
            del self.freeipa.groups["sig"]
            save_model(admin, request, obj, form, change)

        with patch.object(IPAGroupAdmin, "save_model", delete_then_save):
            response = self._post("sig", description="New text", members=[])

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.freeipa.writes, [])

    def test_a_member_who_has_not_signed_the_groups_agreement_is_not_added(self) -> None:
        self.freeipa.add_group("sig")
        self.freeipa.add_agreement("coc", groups=["sig"])

        response = self._post("sig", members=["bob"])

        self.assertEqual(self.freeipa.groups["sig"]["member_user"], [])
        self.assertIn("Cannot add user 'bob' to group 'sig' until they have signed: coc", self._messages(response))

    def test_email_export_keeps_the_direct_members_when_nesting_cannot_be_expanded(self) -> None:
        for username in ("carol", "dave", "erin"):
            self.freeipa.add_user(username, mail=[f"{username}@example.com"])
        self.freeipa.add_user("nomail")
        self.freeipa.add_group("broken")
        self.freeipa.add_group("leads", members=["carol"], member_groups=["broken"])
        self.freeipa.add_group(
            "sig",
            members=["bob", "nomail", "ghost"],
            member_groups=["broken"],
            sponsors=["dave"],
            sponsor_groups=["leads", "gone"],
        )
        self.freeipa.add_group("unrelated", members=["erin"])
        self.freeipa.failures = {("group_find", "broken"): exceptions.FreeIPAError("broke", 500)}

        response = self.client.get(reverse("admin:core_ipagroup_download_emails", args=["sig"]))

        self.assertEqual(
            response.content.decode().split(),
            ["email", "bob@example.com", "carol@example.com", "dave@example.com"],
        )

    def test_export_and_rename_of_a_group_freeipa_does_not_have_are_not_found(self) -> None:
        self.freeipa.add_group("sig")
        for url_name in ("admin:core_ipagroup_download_emails", "admin:core_ipagroup_rename"):
            with self.subTest(url_name=url_name, case="never existed"):
                self.assertEqual(self.client.get(reverse(url_name, args=["gone"])).status_code, 404)

            with self.subTest(url_name=url_name, case="deleted, still in the cached list"):
                self.freeipa.add_group("sig")
                cache.clear()
                self.client.get(reverse("admin:core_ipagroup_changelist"))
                del self.freeipa.groups["sig"]
                cache.delete("freeipa_group_sig")

                self.assertEqual(self.client.get(reverse(url_name, args=["sig"])).status_code, 404)


class AdminGroupDeletionTests(_AdminTestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        self.freeipa.add_group("child")
        self.freeipa.add_group("sig", members=["bob"], member_groups=["child"])

    def _delete(self):
        return self.client.post(reverse("admin:core_ipagroup_delete", args=["sig"]), {"post": "yes"})

    def test_a_group_is_emptied_then_deleted(self) -> None:
        self.assertIn("sig", FreeIPAUser.get("bob").groups_list)

        self._delete()

        self.assertNotIn("sig", self.freeipa.groups)
        self.assertEqual(
            self.freeipa.written(),
            [("group_remove_member", "sig"), ("group_remove_member", "sig"), ("group_del", "sig")],
        )
        # The cached member must not keep the permissions of a group that is gone.
        self.assertNotIn("sig", FreeIPAUser.get("bob").groups_list)

    def test_a_group_that_cannot_be_emptied_is_not_deleted(self) -> None:
        for member in ("bob", "child"):
            with self.subTest(refused=member):
                self.freeipa.add_group("sig", members=["bob"], member_groups=["child"])
                cache.clear()
                self.freeipa.failures = {("group_remove_member", member): "Insufficient access"}

                response = self._delete()

                self.assertIn("sig", self.freeipa.groups)
                self.assertIn("Insufficient access", self._messages(response))
                self.client.cookies.pop("messages", None)

    def test_a_group_freeipa_refuses_to_create_is_reported(self) -> None:
        self.freeipa.failures = {("group_add", "new"): exceptions.DuplicateEntry("group already exists", 4002)}

        response = self.client.post(reverse("admin:core_ipagroup_add"), {"cn": "new"})

        self.assertIn("group already exists", self._messages(response))
        self.assertNotIn("new", self.freeipa.groups)


class AdminRefusedWriteTests(_AdminTestCase):
    def test_a_user_change_freeipa_refuses_is_reported(self) -> None:
        self.freeipa.failures = {("user_mod", "bob"): exceptions.ValidationError("invalid mail", 3009)}

        response = self.client.post(
            reverse("admin:core_ipauser_change", args=["bob"]),
            {"first_name": "Bob", "last_name": "Jones", "email": "new@example.com", "is_active": "on"},
        )

        self.assertIn("invalid mail", self._messages(response))
        self.assertNotIn("successfully", self._messages(response))
        # The owner is only told of an address change that happened.
        self.assertFalse(Email.objects.exists())

    def test_a_user_without_names_is_not_created(self) -> None:
        response = self.client.post(reverse("admin:core_ipauser_add"), {"username": "carol"})

        self.assertIn("requires first_name and last_name", self._messages(response))
        self.assertEqual(self.freeipa.writes, [])

    def test_an_agreement_freeipa_refuses_to_add_disable_enable_or_delete_is_reported(self) -> None:
        self.freeipa.add_agreement("on")
        self.freeipa.add_agreement("off", enabled=False)
        for case, command, name, url, data in (
            ("add", "fasagreement_add", "new", reverse("admin:core_ipafasagreement_add"), {"cn": "new"}),
            (
                "disable",
                "fasagreement_disable",
                "on",
                reverse("admin:core_ipafasagreement_change", args=["on"]),
                {},
            ),
            (
                "enable",
                "fasagreement_enable",
                "off",
                reverse("admin:core_ipafasagreement_change", args=["off"]),
                {"enabled": "on"},
            ),
            (
                "text",
                "fasagreement_mod",
                "on",
                reverse("admin:core_ipafasagreement_change", args=["on"]),
                {"enabled": "on", "description": "New"},
            ),
            ("delete", "fasagreement_del", "on", reverse("admin:core_ipafasagreement_delete", args=["on"]), {"post": "1"}),
        ):
            with self.subTest(case=case):
                self.freeipa.failures = {(command, name): exceptions.FreeIPAError(f"{case} broke", 500)}

                response = self.client.post(url, data)

                self.assertEqual(response.status_code, 302)
                self.assertIn(f"{case} broke", self._messages(response))
                self.assertNotIn("successfully", self._messages(response))
                self.client.cookies.pop("messages", None)

    def test_an_agreement_is_disabled_and_enabled_in_freeipa(self) -> None:
        self.freeipa.add_agreement("coc")
        url = reverse("admin:core_ipafasagreement_change", args=["coc"])
        for data, flag in (({}, "FALSE"), ({"enabled": "on"}, "TRUE")):
            with self.subTest(flag=flag):
                self.client.post(url, data)

                self.assertEqual(self.freeipa.agreements["coc"]["ipaenabledflag"], [flag])

    def test_an_agreement_is_deleted_after_unlinking_whatever_it_has(self) -> None:
        for links in ({}, {"users": ["bob"], "groups": ["sig"]}):
            with self.subTest(links=links):
                self.freeipa.add_agreement("coc", **links)
                cache.clear()

                self.client.post(reverse("admin:core_ipafasagreement_delete", args=["coc"]), {"post": "yes"})

                self.assertNotIn("coc", self.freeipa.agreements)
                self.assertIsNone(FreeIPAFASAgreement.get("coc"))

    def test_an_agreement_the_service_account_may_not_delete_is_reported(self) -> None:
        self.freeipa.add_agreement("coc", groups=["sig"])
        self.freeipa.failures = {("fasagreement_del", "coc"): exceptions.Denied(message="Insufficient access", code=2100)}

        response = self.client.post(reverse("admin:core_ipafasagreement_delete", args=["coc"]), {"post": "yes"})

        self.assertIn("Insufficient access", self._messages(response))
        # Only a refusal over links unlinks: any other leaves the agreement as it was.
        self.assertEqual(self.freeipa.agreements["coc"]["member_group"], ["sig"])

    def test_an_agreement_freeipa_still_refuses_to_delete_after_unlinking_is_reported(self) -> None:
        self.freeipa.add_agreement("coc", groups=["sig"])
        refusal = exceptions.Denied(message="Not allowed to delete User Agreement with linked groups", code=2100)
        self.freeipa.failures = {("fasagreement_del", "coc"): refusal}

        response = self.client.post(reverse("admin:core_ipafasagreement_delete", args=["coc"]), {"post": "yes"})

        self.assertIn("coc", self.freeipa.agreements)
        self.assertIn("linked groups", self._messages(response))

    def test_an_agreement_whose_groups_cannot_be_unlinked_is_not_deleted(self) -> None:
        self.freeipa.add_agreement("coc", groups=["sig"])
        self.freeipa.failures = {("fasagreement_remove_group", "sig"): "Insufficient access"}

        response = self.client.post(reverse("admin:core_ipafasagreement_delete", args=["coc"]), {"post": "yes"})

        self.assertIn("coc", self.freeipa.agreements)
        self.assertIn("Insufficient access", self._messages(response))


class AdminAgreementSaveTests(_AdminTestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        self.freeipa.add_agreement("coc")

    def _change(self, **data: object):
        return self.client.post(reverse("admin:core_ipafasagreement_change", args=["coc"]), {"enabled": "on", **data})

    def test_a_change_of_text_reaches_freeipa(self) -> None:
        self._change(description="Be kind.")

        self.assertEqual(self.freeipa.agreements["coc"]["description"], ["Be kind."])

    def test_a_save_freeipa_will_not_take_says_why(self) -> None:
        for case, failures, reason in (
            (
                "signer refused",
                {("fasagreement_add_user", "bob"): "no such user"},
                "no such user",
            ),
            (
                "server error",
                {("fasagreement_add_user", "bob"): exceptions.FreeIPAError("server broke", 500)},
                "server broke",
            ),
        ):
            with self.subTest(case=case):
                self.freeipa.failures = failures

                response = self._change(users=["bob"])

                self.assertEqual(response.status_code, 302)
                self.assertIn(reason, self._messages(response))
                self.assertNotIn("successfully", self._messages(response))
                self.assertEqual(self.freeipa.agreements["coc"]["memberuser_user"], [])
                self.client.cookies.pop("messages", None)

    def test_an_agreement_deleted_while_it_is_saved_is_not_recreated(self) -> None:
        save_model = IPAFASAgreementAdmin.save_model

        def delete_then_save(admin, request, obj, form, change):
            del self.freeipa.agreements["coc"]
            save_model(admin, request, obj, form, change)

        with patch.object(IPAFASAgreementAdmin, "save_model", delete_then_save):
            response = self._change(users=["bob"])

        self.assertIn("Agreement not found after edit: coc", self._messages(response))
        self.assertEqual(self.freeipa.writes, [])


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

    def test_fas_attributes_are_saved_although_the_fresh_read_fails(self) -> None:
        user_mod = self.freeipa.user_mod

        def fail_reads_afterwards(username: str, **options: object) -> dict[str, object]:
            self.freeipa.failures = {("user_show", "bob"): exceptions.FreeIPAError("read broke", 500)}
            return user_mod(username, **options)

        self.freeipa.user_mod = fail_reads_afterwards

        self._change(first_name="Robert", fasTimezone="Europe/Madrid")

        self.assertIn(
            ["fasTimezone=Europe/Madrid"], [options.get("o_setattr") for _cmd, _name, options in self.freeipa.writes]
        )

    def test_the_change_page_lists_attributes_freeipa_sends_as_single_values(self) -> None:
        self.freeipa.users["bob"]["nsaccountlock"] = False

        response = self.client.get(reverse("admin:core_ipauser_change", args=["bob"]))

        self.assertIn(("nsaccountlock", "False"), response.context["freeipa_attribute_rows"])
        self.assertIn(("sn", "Jones"), response.context["freeipa_attribute_rows"])

    def test_the_change_page_of_a_user_freeipa_cannot_read_goes_back_to_the_list(self) -> None:
        self.freeipa.failures = {("user_show", "bob"): exceptions.FreeIPAError("lookup broke", 500)}

        response = self.client.get(reverse("admin:core_ipauser_change", args=["bob"]))

        self.assertRedirects(response, reverse("admin:core_ipauser_changelist"), fetch_redirect_response=False)
        self.assertIn("lookup broke", self._messages(response))
