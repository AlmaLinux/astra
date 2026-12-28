from django.test import TestCase, override_settings
from django.urls import reverse


class BootstrapValidationFeedbackTests(TestCase):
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
