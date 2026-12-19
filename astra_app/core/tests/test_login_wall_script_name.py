from unittest.mock import patch

from django.contrib.auth.models import AnonymousUser
from django.http import JsonResponse
from django.test import RequestFactory, TestCase, override_settings

from core.views_users import user_profile_detail_api


class LoginWallScriptNameTests(TestCase):
    """Gunicorn hands a client-sent SCRIPT_NAME header to Django, which prepends it to request.path.

    The test client reproduces that: the path becomes PATH_INFO and the kwarg becomes SCRIPT_NAME.
    """

    def _assert_login_wall_holds(self, script_name: str) -> None:
        response = self.client.get(
            "/api/v1/groups", SCRIPT_NAME=script_name, headers={"Accept": "application/json"}
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"ok": False, "error": "Authentication required."})

    def test_allowed_prefix_in_script_name_does_not_bypass_login(self) -> None:
        self._assert_login_wall_holds("/register")

    def test_login_wall_matches_path_info_even_if_script_name_is_honoured(self) -> None:
        # Defence in depth: the middleware must not rely on FORCE_SCRIPT_NAME.
        with override_settings(FORCE_SCRIPT_NAME=None):
            for script_name in ("/register", "/_ci", "/admin", "/static"):
                with self.subTest(script_name=script_name):
                    self._assert_login_wall_holds(script_name)

    def test_script_name_cannot_hide_a_request_from_the_access_log(self) -> None:
        with self.assertLogs("astra.access", level="INFO") as logs:
            self.client.get("/login", SCRIPT_NAME="/_ci")
        self.assertTrue(logs.records)


@override_settings(USER_PROFILE_RATE_LIMIT_LIMIT=1, USER_PROFILE_RATE_LIMIT_WINDOW_SECONDS=600)
class AnonymousProfileDetailThrottleTests(TestCase):
    def _status(self, ip: str) -> int:
        request = RequestFactory().get("/api/v1/users/bob/profile/detail", REMOTE_ADDR=ip)
        request.user = AnonymousUser()
        with (
            patch("core.views_users._profile_context_for_request", return_value={}),
            patch("core.views_users._build_user_profile_detail_payload", return_value={}),
        ):
            response = user_profile_detail_api(request, "bob")
        assert isinstance(response, JsonResponse)
        return response.status_code

    def test_anonymous_callers_are_throttled_per_client_ip(self) -> None:
        self.assertEqual(
            [self._status("203.0.113.1"), self._status("203.0.113.1"), self._status("203.0.113.2")],
            [200, 429, 200],
        )
