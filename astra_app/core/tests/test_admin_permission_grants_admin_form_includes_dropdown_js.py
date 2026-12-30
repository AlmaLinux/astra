from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users


class AdminPermissionGrantFormMediaTests(TestCase):
    def test_add_form_includes_principal_dropdown_js_and_fields(self) -> None:
        admin_username = "alice"
        freeipa_admin = FreeIPAUser(admin_username, {"uid": [admin_username], "memberof_group": ["admins"]})

        login_as_freeipa(self.client, admin_username)

        with (
            patch_freeipa_users(freeipa_admin),
            patch(
                "core.freeipa.user.FreeIPAUser.all",
                return_value=[
                    FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": []}),
                    FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": []}),
                ],
            ),
            patch(
                "core.freeipa.group.FreeIPAGroup.all",
                return_value=[
                    FreeIPAGroup("group-a"),
                    FreeIPAGroup("group-b"),
                ],
            ),
        ):
            url = reverse("admin:core_freeipapermissiongrant_add")
            resp = self.client.get(url)

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "core/js/admin_permission_grants_principal_dropdown.js")
        self.assertContains(resp, 'id="id_principal_type"')
        self.assertContains(resp, 'id="id_principal_name"')

    def test_a_permission_can_be_granted_to_a_group(self) -> None:
        freeipa_admin = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        login_as_freeipa(self.client, "alice")

        with patch_freeipa_users(freeipa_admin), patch("core.freeipa.group.FreeIPAGroup.all", return_value=[FreeIPAGroup("group-a")]):
            response = self.client.post(
                reverse("admin:core_freeipapermissiongrant_add"),
                data={"permission": "astra.add_election", "principal_type": "group", "principal_name": "group-a"},
            )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            FreeIPAPermissionGrant.objects.filter(
                permission="astra.add_election", principal_type="group", principal_name="group-a",
            ).exists()
        )

    def test_a_permission_astra_does_not_know_is_refused(self) -> None:
        freeipa_admin = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        login_as_freeipa(self.client, "alice")

        with patch_freeipa_users(freeipa_admin), patch("core.freeipa.group.FreeIPAGroup.all", return_value=[FreeIPAGroup("group-a")]):
            response = self.client.post(
                reverse("admin:core_freeipapermissiongrant_add"),
                # One letter too many.
                data={"permission": "astra.add_memberships", "principal_type": "group", "principal_name": "group-a"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn("permission", response.context["adminform"].form.errors)
        self.assertFalse(FreeIPAPermissionGrant.objects.filter(principal_name="group-a").exists())

        # The model refuses it too, so no other way of creating a grant can validate it.
        grant = FreeIPAPermissionGrant(permission="astra.add_memberships", principal_type="group", principal_name="group-a")
        with self.assertRaises(ValidationError) as raised:
            grant.full_clean()
        self.assertEqual(list(raised.exception.message_dict), ["permission"])

    def test_a_grant_of_an_unknown_permission_opens_is_marked_and_can_be_deleted(self) -> None:
        freeipa_admin = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        login_as_freeipa(self.client, "alice")
        grant = FreeIPAPermissionGrant.objects.create(
            permission="astra.add_memberships", principal_type="group", principal_name="group-a",
        )

        with patch_freeipa_users(freeipa_admin), patch("core.freeipa.group.FreeIPAGroup.all", return_value=[FreeIPAGroup("group-a")]):
            changelist = self.client.get(reverse("admin:core_freeipapermissiongrant_changelist"))
            change = self.client.get(reverse("admin:core_freeipapermissiongrant_change", args=[grant.pk]))
            self.client.post(reverse("admin:core_freeipapermissiongrant_delete", args=[grant.pk]), data={"post": "yes"})

        self.assertContains(changelist, "Unknown, grants nothing")
        # Kept selected, so the admin sees what was typed.
        self.assertEqual(change.context["adminform"].form["permission"].value(), "astra.add_memberships")
        self.assertContains(change, "Unknown, grants nothing")
        self.assertFalse(FreeIPAPermissionGrant.objects.filter(pk=grant.pk).exists())

    def test_the_change_form_keeps_a_principal_freeipa_no_longer_has(self) -> None:
        freeipa_admin = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        login_as_freeipa(self.client, "alice")

        for principal_type in ("user", "group"):
            grant = FreeIPAPermissionGrant.objects.create(
                permission="core.add_election", principal_type=principal_type, principal_name="gone",
            )
            with (
                self.subTest(principal_type),
                patch_freeipa_users(freeipa_admin),
                patch("core.freeipa.group.FreeIPAGroup.all", return_value=[FreeIPAGroup("group-a")]),
                patch("core.freeipa.user.FreeIPAUser.all", return_value=[freeipa_admin]),
            ):
                response = self.client.get(reverse("admin:core_freeipapermissiongrant_change", args=[grant.pk]))

                # Without the option, saving the page would have to move the grant to someone else.
                self.assertContains(response, '<option value="gone" selected>gone</option>', html=True)
