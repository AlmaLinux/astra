from django.test import TestCase, override_settings


@override_settings(SENTRY_DSN="https://public@example.ingest.sentry.io/1")
class SentryTunnelIsNotServedByDjangoTests(TestCase):
    """Caddy forwards /_ci/envelope/ to Sentry; a request that reaches Django is not tunnelled."""

    def test_anonymous_post_is_treated_like_any_other_protected_path(self) -> None:
        response = self.client.post(
            "/_ci/envelope/",
            data=b'{"dsn":"https://public@example.ingest.sentry.io/1"}\n{}',
            content_type="application/x-sentry-envelope",
        )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith("/login"))
