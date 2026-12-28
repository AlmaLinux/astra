
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import IPAUser
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users


_ADMIN_ROW = {"uid": ["admin"], "memberof_group": ["admins"]}
_PRIVATE_ROW = {
    "uid": ["sej7278"],
    "givenname": ["Sam"],
    "sn": ["Jones"],
    "mail": ["sej7278@example.org"],
    "fasIsPrivate": ["TRUE"],
    "memberof_group": ["devs"],
}


@contextmanager
def _patch_raw_directory(rows: dict[str, dict[str, list[str]]]) -> Iterator[MagicMock]:
    """Serve raw FreeIPA rows through the real `FreeIPAUser` constructor, so privacy redaction runs.

    Yields the mock FreeIPA client every service call goes through; `user_mod` calls are recorded on it.
    """

    def build(username: str, *, respect_privacy: bool = True) -> FreeIPAUser | None:
        row = rows.get(username)
        return FreeIPAUser(username, row, respect_privacy=respect_privacy) if row else None

    client = MagicMock()
    with (
        patch("core.freeipa.user.FreeIPAUser.get", side_effect=build),
        patch(
            "core.freeipa.user.FreeIPAUser.get_many",
            side_effect=lambda usernames, **kw: {u: build(u, **kw) for u in usernames if u in rows},
        ),
        patch(
            "core.freeipa.user.FreeIPAUser.all",
            side_effect=lambda **kw: [build(username, **kw) for username in rows],
        ),
        patch("core.freeipa.user.with_freeipa_service_client_retry", side_effect=lambda _get, fn: fn(client)),
        patch("core.freeipa.group.FreeIPAGroup.all", return_value=[SimpleNamespace(cn="devs", fas_group=False)]),
        patch("core.freeipa.user.FreeIPAUser.otp_tokens", return_value=[]),
        patch("core.freeipa.agreement.FreeIPAFASAgreement.all", return_value=[]),
    ):
        yield client


class AdminIPAUserPrivateUserTests(TestCase):
    """Admins see and edit the real record of a user who made their profile private."""

    @classmethod
    def setUpTestData(cls) -> None:
        ContentType.objects.get_for_model(IPAUser)

    def setUp(self) -> None:
        super().setUp()
        login_as_freeipa(self.client, "admin")
        self.url = reverse("admin:core_ipauser_change", args=["sej7278"])

    def test_changelist_shows_and_finds_private_user_by_email(self) -> None:
        with _patch_raw_directory({"admin": _ADMIN_ROW, "sej7278": _PRIVATE_ROW}):
            resp = self.client.get(reverse("admin:core_ipauser_changelist"), {"q": "sej7278@example.org"})

        self.assertEqual([user.email for user in resp.context["cl"].result_list], ["sej7278@example.org"])

    def test_change_form_shows_real_name_and_email_for_private_user(self) -> None:
        with _patch_raw_directory({"admin": _ADMIN_ROW, "sej7278": _PRIVATE_ROW}):
            resp = self.client.get(self.url)

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'value="sej7278@example.org"')
        self.assertContains(resp, 'value="Sam"')
        self.assertContains(resp, 'value="Jones"')

    def _post(self, *, omit: tuple[str, ...] = (), **changes: str) -> MagicMock:
        """POST the change form (unchanged unless `changes`; an unticked box is `omit`ted); return the client mock."""
        post = {
            "username": "sej7278",
            "_save": "Save",
            "first_name": "Sam",
            "last_name": "Jones",
            "email": "sej7278@example.org",
            "is_active": "on",
            "initial-first_name": "Sam",
            "initial-last_name": "Jones",
            "initial-email": "sej7278@example.org",
            "initial-is_active": "True",
            "fasIsPrivate": "on",
            "groups": ["devs"],
            "initial-groups": ["devs"],
            **changes,
        }
        for name in omit:
            del post[name]
        with _patch_raw_directory({"admin": _ADMIN_ROW, "sej7278": _PRIVATE_ROW}) as client:
            with patch("core.admin.freeipa.send_email_change_notice") as notice:
                resp = self.client.post(self.url, data=post)
            self.assertEqual(resp.status_code, 302)
        client.notice = notice
        return client

    def test_disabling_private_user_keeps_real_name_and_email(self) -> None:
        client = self._post(omit=("is_active",))

        identity_calls = [c.kwargs for c in client.user_mod.call_args_list if "o_nsaccountlock" in c.kwargs]
        self.assertEqual(len(identity_calls), 1)
        self.assertTrue(identity_calls[0]["o_nsaccountlock"])
        self.assertEqual(identity_calls[0]["o_givenname"], "Sam")
        self.assertEqual(identity_calls[0]["o_sn"], "Jones")
        self.assertEqual(identity_calls[0]["o_mail"], "sej7278@example.org")

    def test_email_change_on_private_user_notifies_the_old_address(self) -> None:
        client = self._post(email="new@example.org")

        client.notice.assert_called_once_with(
            username="sej7278", attr="mail", old="sej7278@example.org", new="new@example.org"
        )

    def test_change_form_shows_all_available_freeipa_attributes(self) -> None:
        login_as_freeipa(self.client, "admin")

        admin_user = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": ["admins"]})
        target_user = FreeIPAUser(
            "sej7278",
            {
                "uid": ["sej7278"],
                "mail": ["sej7278@example.org"],
                "telephonenumber": ["+1-555-0100"],
                "fasstatusnote": ["Temporary contractor"],
                "memberof_group": ["packager"],
                "memberofindirect_group": ["cla_done"],
            },
        )

        with (
            patch_freeipa_users(admin_user, target_user),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.otp_tokens", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, target_user]),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.all", return_value=[]),
        ):
            url = reverse("admin:core_ipauser_change", args=["sej7278"])
            resp = self.client.get(url)

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "FreeIPA Attributes")
        self.assertContains(resp, "telephonenumber")
        self.assertContains(resp, "+1-555-0100")
        self.assertContains(resp, "fasstatusnote")
        self.assertContains(resp, "Temporary contractor")

    def test_change_form_escapes_rendered_freeipa_attribute_values(self) -> None:
        login_as_freeipa(self.client, "admin")

        admin_user = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": ["admins"]})
        dangerous_value = '<img src=x onerror="alert(1)">'
        target_user = FreeIPAUser(
            "sej7278",
            {
                "uid": ["sej7278"],
                "mail": ["sej7278@example.org"],
                "fasstatusnote": [dangerous_value],
                "memberof_group": ["packager"],
            },
        )

        with (
            patch_freeipa_users(admin_user, target_user),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.otp_tokens", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, target_user]),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.all", return_value=[]),
        ):
            url = reverse("admin:core_ipauser_change", args=["sej7278"])
            resp = self.client.get(url)

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;")
        self.assertNotContains(resp, dangerous_value)

    def test_change_form_renders_multivalued_freeipa_attributes_as_comma_separated_text(self) -> None:
        login_as_freeipa(self.client, "admin")

        admin_user = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": ["admins"]})
        target_user = FreeIPAUser(
            "sej7278",
            {
                "uid": ["sej7278"],
                "mail": ["sej7278@example.org"],
                "ipaSshPubKey": ["ssh-ed25519 AAAA", "ssh-rsa BBBB"],
                "memberof_group": ["packager", "  ", "docs"],
            },
        )

        with (
            patch_freeipa_users(admin_user, target_user),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.otp_tokens", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, target_user]),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.all", return_value=[]),
        ):
            url = reverse("admin:core_ipauser_change", args=["sej7278"])
            resp = self.client.get(url)

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "ipaSshPubKey")
        self.assertContains(resp, "ssh-ed25519 AAAA, ssh-rsa BBBB")
        self.assertContains(resp, "memberof_group")
        self.assertContains(resp, "packager, docs")
        self.assertNotContains(resp, "['ssh-ed25519 AAAA', 'ssh-rsa BBBB']")
