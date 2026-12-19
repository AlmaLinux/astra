from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import MembershipType
from core.tests.utils_test_data import ensure_core_categories, login_as_freeipa, patch_freeipa_users


class BootstrapValidationFeedbackTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror Members",
                "group_cn": "mirror-members",
                "category_id": "mirror",
                "sort_order": 1,
                "enabled": True,
            },
        )

    @override_settings(REGISTRATION_OPEN=True)
    def test_registration_required_fields_render_and_invalid_post_shows_bootstrap_feedback(self) -> None:
        resp = self.client.get(reverse("register"))
        self.assertEqual(resp.status_code, 200)

        html = resp.content.decode("utf-8")
        self.assertIn('data-register-root=""', html)
        self.assertIn(f'data-register-api-url="{reverse("api-register")}"', html)
        payload = self.client.get(reverse("api-register")).json()
        self.assertTrue(payload["registration_open"])
        self.assertFalse(payload["form"]["is_bound"])
        fields = {field["name"]: field for field in payload["form"]["fields"]}
        self.assertTrue(fields["username"]["required"])
        self.assertTrue(fields["first_name"]["required"])
        self.assertTrue(fields["last_name"]["required"])
        self.assertTrue(fields["email"]["required"])

        resp2 = self.client.post(
            reverse("api-register"),
            data={
                "username": "",
                "first_name": "",
                "last_name": "",
                "email": "",
                "invitation_token": "",
            },
            follow=False,
        )
        self.assertEqual(resp2.status_code, 400)

        errors2 = resp2.json()["errors"]
        self.assertIn("This field is required.", errors2["username"])
        self.assertIn("This field is required.", errors2["first_name"])
        self.assertIn("This field is required.", errors2["last_name"])
        self.assertIn("This field is required.", errors2["email"])
        self.assertIn("You must be over 16 years old to create an account", errors2["over_16"])

    def test_membership_request_mirror_invalid_urls_show_bootstrap_feedback(self) -> None:
        login_as_freeipa(self.client, "alice")

        mirror_type = MembershipType.objects.enabled().filter(category_id="mirror").first()
        self.assertIsNotNone(mirror_type)
        mirror_code = str(mirror_type.code)

        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        with (
            patch_freeipa_users(alice),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None),
        ):
            resp = self.client.get(reverse("membership-request"))
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, 'data-membership-request-form-root=""')
            self.assertContains(resp, f'data-membership-request-form-api-url="{reverse("api-membership-request-form-detail")}"')
            self.assertContains(resp, f'data-membership-request-form-submit-url="{reverse("api-membership-request-submit")}"')
            self.assertNotContains(resp, 'id="membership-request-form"')

            resp2 = self.client.post(
                reverse("api-membership-request-submit"),
                data={
                    "membership_type": mirror_code,
                    "q_domain": "not a url",
                    "q_pull_request": "also not a url",
                },
            )

        self.assertEqual(resp2.status_code, 400)
        errors = resp2.json()["errors"]
        self.assertIn("Enter a valid URL.", errors["q_domain"])
        self.assertIn("Enter a valid URL.", errors["q_pull_request"])
