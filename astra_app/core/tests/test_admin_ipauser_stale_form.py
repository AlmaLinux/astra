from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import IPAUser
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users


class AdminIPAUserStaleFormTests(TestCase):
    """Saving a user applies only the fields the admin changed since the form was rendered."""

    @classmethod
    def setUpTestData(cls) -> None:
        ContentType.objects.get_for_model(IPAUser)

    def _save(self, *, mutate, post: dict[str, object]) -> tuple[FreeIPAUser, list[str], list[str], list[bool]]:
        """Open the change form, run `mutate(user)` behind it, then POST; return what was applied."""
        login_as_freeipa(self.client, "alice")
        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        user = FreeIPAUser(
            "bobby",
            {
                "uid": ["bobby"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.org"],
                "memberof_group": ["admins", "devs"],
            },
        )
        saved_active: list[bool] = []
        with (
            patch_freeipa_users(admin_user, user),
            patch(
                "core.freeipa.group.FreeIPAGroup.all",
                return_value=[SimpleNamespace(cn=cn) for cn in ("admins", "devs", "ops")],
            ),
            patch("core.freeipa.user.FreeIPAUser.otp_tokens", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, user]),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.all", return_value=[]),
            patch.object(user, "save", side_effect=lambda: saved_active.append(user.is_active)),
            patch.object(user, "add_to_group") as add,
            patch.object(user, "remove_from_group") as remove,
        ):
            url = reverse("admin:core_ipauser_change", args=["bobby"])
            page = self.client.get(url)
            self.assertContains(page, 'name="initial-is_active"')
            self.assertContains(page, 'name="initial-groups"')
            mutate(user)
            resp = self.client.post(url, data={"username": "bobby","_save": "Save", **post})
        self.assertEqual(resp.status_code, 302)
        return user, [c.args[0] for c in add.call_args_list], [c.args[0] for c in remove.call_args_list], saved_active

    def test_group_gained_after_render_is_kept(self) -> None:
        _, adds, removes, _ = self._save(
            mutate=lambda u: setattr(u, "direct_groups_list", ["admins", "devs", "ops"]),
            post={
                "first_name": "Alice",
                "last_name": "User",
                "email": "alice@example.org",
                "is_active": "on",
                "initial-is_active": "True",
                "groups": ["admins", "devs"],
                "initial-groups": ["admins", "devs"],
            },
        )
        self.assertEqual(removes, [])
        self.assertEqual(adds, [])

    def test_real_group_change_still_applies(self) -> None:
        _, adds, removes, _ = self._save(
            mutate=lambda u: None,
            post={
                "first_name": "Alice",
                "last_name": "User",
                "email": "alice@example.org",
                "is_active": "on",
                "initial-is_active": "True",
                "groups": ["admins", "ops"],
                "initial-groups": ["admins", "devs"],
            },
        )
        self.assertEqual(removes, ["devs"])

    def test_account_disabled_after_render_stays_disabled(self) -> None:
        _, _, _, saved_active = self._save(
            mutate=lambda u: setattr(u, "is_active", False),
            post={
                "first_name": "Alice",
                "last_name": "User",
                "email": "alice@example.org",
                "is_active": "on",
                "initial-is_active": "True",
                "groups": ["admins", "devs"],
                "initial-groups": ["admins", "devs"],
            },
        )
        self.assertEqual(saved_active, [False])

    def test_unchanged_name_does_not_overwrite_concurrent_rename(self) -> None:
        def rename(u: FreeIPAUser) -> None:
            u.last_name = "Smith"

        user, _, _, _ = self._save(
            mutate=rename,
            post={
                "first_name": "Alicia",
                "last_name": "User",
                "email": "alice@example.org",
                "is_active": "on",
                "initial-first_name": "Alice",
                "initial-last_name": "User",
                "initial-email": "alice@example.org",
                "initial-is_active": "True",
                "groups": ["admins", "devs"],
                "initial-groups": ["admins", "devs"],
            },
        )
        self.assertEqual((user.first_name, user.last_name), ("Alicia", "Smith"))

    def test_admin_disabling_account_still_applies(self) -> None:
        _, _, _, saved_active = self._save(
            mutate=lambda u: None,
            post={
                "first_name": "Alice",
                "last_name": "User",
                "email": "alice@example.org",
                "initial-is_active": "True",
                "groups": ["admins", "devs"],
                "initial-groups": ["admins", "devs"],
            },
        )
        self.assertEqual(saved_active, [False])
