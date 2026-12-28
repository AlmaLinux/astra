
import json
from dataclasses import dataclass, field
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.conf import settings
from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings

from core.freeipa.utils import first_attr_ci
from core.tests.utils_test_data import (
    capture_sent_emails,
    ensure_membership_type,
    patch_freeipa_users,
    request_with_session,
)
from core.views_settings.profile import (
    settings_emails_api,
    settings_keys_api,
    settings_profile_api,
    settings_socials_api,
)
from core.views_users import user_profile_detail_api


@dataclass
class _DummyFreeIPAUser:
    username: str = "alice"
    first_name: str = ""
    last_name: str = ""
    email: str = ""
    fas_is_private: bool = False
    _user_data: dict | None = None
    groups_list: list[str] = field(default_factory=list)

    @property
    def full_name(self) -> str:
        full_name = f"{self.first_name} {self.last_name}".strip()
        return full_name or self.username

    @property
    def timezone(self) -> str:
        # Derived from _user_data so the simulated user_mod updates it too.
        return str(first_attr_ci(self._user_data or {}, "fasTimezone") or "").strip()

    def get_full_name(self) -> str:
        return self.full_name


class FASAttributesTests(TestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.factory = RequestFactory()
        self._agreements_enabled_patcher = patch(
            "core.views_settings.shell.has_enabled_agreements",
            autospec=True,
            return_value=False,
        )
        self._agreements_enabled_patcher.start()
        self.addCleanup(self._agreements_enabled_patcher.stop)

    def _seed_valid_country_code(self, fu: _DummyFreeIPAUser, *, code: str = "US") -> None:
        data = fu._user_data or {}
        country_attr = settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR
        data[country_attr] = [code]
        fu._user_data = data

    def _auth_user(self, username: str = "alice"):
        return SimpleNamespace(is_authenticated=True, get_username=lambda: username)

    def _load_profile(self, fu: _DummyFreeIPAUser):
        req = self.factory.get(f"/user/{fu.username}/")
        request_with_session(req)
        req.user = self._auth_user(fu.username)

        with patch_freeipa_users(fu):
            with patch("core.views_users.FreeIPAGroup.all", autospec=True, return_value=[]):
                with patch("core.views_users.has_enabled_agreements", autospec=True, return_value=False):
                    with patch(
                        "core.views_users.resolve_avatar_urls_for_users",
                        autospec=True,
                        return_value=({}, 0, 0),
                    ):
                        with patch(
                            "core.views_users.membership_review_permissions",
                            autospec=True,
                            return_value={
                                "membership_can_view": False,
                                "membership_can_add": False,
                                "membership_can_change": False,
                                "membership_can_delete": False,
                            },
                        ):
                            resp = user_profile_detail_api(req, fu.username)

        self.assertEqual(resp.status_code, 200)
        payload = json.loads(resp.content)
        summary = payload["summary"]
        return {
            "pronouns": summary.get("pronouns", ""),
            "fu": SimpleNamespace(
                full_name=summary.get("full_name", ""),
                email=summary.get("email", ""),
            ),
        }

    @staticmethod
    def _apply_user_mod_to_dummy(fu: _DummyFreeIPAUser, call_kwargs: dict):
        """Apply user_mod-style updates to our dummy user.

        This lets tests verify that a subsequent profile load reflects changes.
        """

        data = fu._user_data or {}

        # direct updates like o_givenname
        for k, v in call_kwargs.items():
            if not k.startswith("o_"):
                continue
            if k in {"o_addattr", "o_setattr", "o_delattr"}:
                continue
            attr = k[2:]
            if attr == "mail":
                fu.email = str(v)
            if attr == "givenname":
                fu.first_name = str(v)
            if attr == "sn":
                fu.last_name = str(v)
            data[attr] = [str(v)]

        def _ensure_list(attr: str) -> list[str]:
            cur = data.get(attr)
            if cur is None:
                data[attr] = []
                return data[attr]
            if isinstance(cur, list):
                return cur
            data[attr] = [str(cur)]
            return data[attr]

        # setattrs like ["fasLocale=en_US", "fasTimezone="]
        for item in (call_kwargs.get("o_setattr", []) or []):
            if "=" not in item:
                continue
            attr, value = item.split("=", 1)
            if value == "":
                data.pop(attr, None)
            else:
                data[attr] = [value]

        # addattrs like ["fasPronoun=she/her", ...]
        for item in (call_kwargs.get("o_addattr", []) or []):
            if "=" not in item:
                continue
            attr, value = item.split("=", 1)
            cur_list = _ensure_list(attr)
            if value not in cur_list:
                cur_list.append(value)

        # delattrs like ["fasPronoun=she/her", "fasLocale="]
        for item in (call_kwargs.get("o_delattr", []) or []):
            if "=" not in item:
                continue
            attr, value = item.split("=", 1)
            if value == "":
                data.pop(attr, None)
                continue
            cur_list = _ensure_list(attr)
            data[attr] = [v for v in cur_list if v != value]
            if not data[attr]:
                data.pop(attr, None)

        fu._user_data = data

    def _assert_user_mod_called_with_sets(self, user_mod: Mock, username: str, *, add=None, set_=None, del_=None, direct=None):
        add = set(add or [])
        set_ = set(set_ or [])
        del_ = set(del_ or [])
        direct = dict(direct or {})

        self.assertTrue(user_mod.called)
        call_args, call_kwargs = user_mod.call_args
        self.assertEqual(call_args[0], username)

        for k, v in direct.items():
            self.assertEqual(call_kwargs.get(k), v)

        got_add = set(call_kwargs.get("o_addattr", []) or [])
        got_set = set(call_kwargs.get("o_setattr", []) or [])
        got_del = set(call_kwargs.get("o_delattr", []) or [])

        self.assertEqual(got_add, add)
        self.assertEqual(got_set, set_)
        self.assertEqual(got_del, del_)

    def _assert_json(self, response, status: int) -> dict:
        self.assertEqual(response.status_code, status, response.content)
        return json.loads(response.content)

    def test_profile_save_leaves_social_attributes_alone(self):
        # An empty social field means "delete it", so Profile must not read them at all.
        social = {
            "fasIRCNick": ["irc://alice"],
            "fasWebsiteUrl": ["https://example.com"],
            "fasRssUrl": ["https://example.com/rss.xml"],
            "fasGitHubUsername": ["alice-1"],
            "fasGitLabUsername": ["alice_1"],
        }
        base = {"givenname": "Alicia", "sn": "User", "country_code": "US"}
        for posted in (base, base | dict.fromkeys(social, "")):
            with self.subTest(posted=sorted(posted)):
                cache.clear()
                fu = _DummyFreeIPAUser(
                    first_name="Alice",
                    last_name="User",
                    _user_data={"cn": ["Alice User"], "givenname": ["Alice"], "sn": ["User"], **social},
                )
                self._seed_valid_country_code(fu)
                client = SimpleNamespace(user_mod=Mock())
                req = self.factory.post("/api/v1/settings/profile", data=posted)
                request_with_session(req)
                req.user = self._auth_user()

                with patch_freeipa_users(fu):
                    with patch("core.ipa_user_attrs.FreeIPAUser.get_client", autospec=True, return_value=client):
                        resp = settings_profile_api(req)

                self.assertTrue(self._assert_json(resp, 200)["changed"])
                self._assert_user_mod_called_with_sets(
                    client.user_mod, "alice", direct={"o_givenname": "Alicia", "o_cn": "Alicia User"}
                )

    def _socials_user(self, **social: list[str]) -> _DummyFreeIPAUser:
        fu = _DummyFreeIPAUser(
            first_name="Alice",
            last_name="User",
            _user_data={"cn": ["Alice User"], "givenname": ["Alice"], "sn": ["User"], **social},
        )
        self._seed_valid_country_code(fu)
        return fu

    def _post_socials(self, fu: _DummyFreeIPAUser, data: dict[str, str]):
        """POST the Socials form for `fu`; returns the response and the mocked FreeIPA client."""
        client = SimpleNamespace(user_mod=Mock())
        client.user_mod.side_effect = lambda _username, **kwargs: self._apply_user_mod_to_dummy(fu, kwargs)
        req = self.factory.post("/api/v1/settings/socials", data=data)
        request_with_session(req)
        req.user = self._auth_user()
        with patch_freeipa_users(fu):
            with patch("core.ipa_user_attrs.FreeIPAUser.get_client", autospec=True, return_value=client):
                response = settings_socials_api(req)
        return response, client

    def test_socials_save_leaves_profile_attributes_alone(self):
        profile = {
            "fasPronoun": ["she/her"],
            "fasLocale": ["en_US"],
            "fasTimezone": ["UTC"],
        }
        fu = self._socials_user(**profile)
        ignored = {
            "givenname": "Mallory",
            "sn": "",
            "country_code": "FR",
            "fasPronoun": "",
            "fasLocale": "",
            "fasTimezone": "",
        }

        response, client = self._post_socials(fu, ignored | {"fasGitHubUsername": "alice-1"})

        self.assertTrue(self._assert_json(response, 200)["changed"])
        self._assert_user_mod_called_with_sets(client.user_mod, "alice", set_={"fasGitHubUsername=alice-1"})
        self.assertFalse(set(client.user_mod.call_args.kwargs) & {"o_givenname", "o_sn", "o_cn"})

    def test_socials_set_all_fields(self):
        fu = self._socials_user()

        response, client = self._post_socials(
            fu,
            {
                "fasWebsiteUrl": "https://example.com",
                "fasRssUrl": "https://example.com/rss.xml",
                "fasIRCNick": "alice\nmatrix://matrix.example/alice",
                "fasGitHubUsername": "alice-1",
                "fasGitLabUsername": "alice_1",
            },
        )

        self.assertEqual(self._assert_json(response, 200), {"ok": True, "changed": True, "skipped_fields": []})
        self._assert_user_mod_called_with_sets(
            client.user_mod,
            "alice",
            add={
                "fasWebsiteUrl=https://example.com",
                "fasRssUrl=https://example.com/rss.xml",
                "fasIRCNick=irc://alice",
                "fasIRCNick=matrix://matrix.example/alice",
            },
            set_={"fasGitHubUsername=alice-1", "fasGitLabUsername=alice_1"},
        )

    def test_socials_edit_all_fields(self):
        fu = self._socials_user(
            fasWebsiteUrl=["https://old.example.com"],
            fasRssUrl=["https://old.example.com/rss.xml"],
            fasIRCNick=["irc://alice", "matrix://matrix.old/alice"],
            fasGitHubUsername=["alice-old"],
            fasGitLabUsername=["alice_old"],
        )

        response, client = self._post_socials(
            fu,
            {
                "fasWebsiteUrl": "https://new.example.com",
                "fasRssUrl": "https://old.example.com/rss.xml\nhttps://new.example.com/rss.xml",
                "fasIRCNick": "alice:new.irc.example\n@alice:matrix.example",
                "fasGitHubUsername": "alice-1",
                "fasGitLabUsername": "alice_1",
            },
        )

        self.assertTrue(self._assert_json(response, 200)["changed"])
        self._assert_user_mod_called_with_sets(
            client.user_mod,
            "alice",
            add={
                "fasWebsiteUrl=https://new.example.com",
                "fasRssUrl=https://new.example.com/rss.xml",
                "fasIRCNick=irc://new.irc.example/alice",
                "fasIRCNick=matrix://matrix.example/alice",
            },
            set_={"fasGitHubUsername=alice-1", "fasGitLabUsername=alice_1"},
            del_={
                "fasWebsiteUrl=https://old.example.com",
                "fasIRCNick=irc://alice",
                "fasIRCNick=matrix://matrix.old/alice",
            },
        )

    def test_socials_clear_all_fields(self):
        fu = self._socials_user(
            fasWebsiteUrl=["https://example.com"],
            fasRssUrl=["https://example.com/rss.xml"],
            fasIRCNick=["irc://alice", "matrix://matrix.example/alice"],
            fasGitHubUsername=["alice-1"],
            fasGitLabUsername=["alice_1"],
        )
        fields = ["fasWebsiteUrl", "fasRssUrl", "fasIRCNick", "fasGitHubUsername", "fasGitLabUsername"]

        response, client = self._post_socials(fu, dict.fromkeys(fields, ""))

        self.assertTrue(self._assert_json(response, 200)["changed"])
        self._assert_user_mod_called_with_sets(
            client.user_mod,
            "alice",
            del_={
                "fasWebsiteUrl=https://example.com",
                "fasRssUrl=https://example.com/rss.xml",
                "fasIRCNick=irc://alice",
                "fasIRCNick=matrix://matrix.example/alice",
                "fasGitHubUsername=",
                "fasGitLabUsername=",
            },
        )

    def test_socials_refuses_invalid_values_under_their_field_and_writes_nothing(self):
        for name, value in (
            ("fasIRCNick", "mattermost://chat.example.org/alice"),
            ("fasWebsiteUrl", "ftp://example.org"),
            ("fasRssUrl", "javascript:alert(1)"),
            ("fasGitHubUsername", "-bad-"),
            ("fasGitLabUsername", "-bad-"),
        ):
            with self.subTest(name):
                cache.clear()
                with self.assertLogs("core.views_settings", level="WARNING") as logs:
                    response, client = self._post_socials(self._socials_user(), {name: value})

                self.assertEqual(list(self._assert_json(response, 400)["errors"]), [name])
                client.user_mod.assert_not_called()
                self.assertIn("Socials form validation failed", logs.output[0])

    def test_socials_reports_attrs_freeipa_refused_as_form_field_names(self):
        with patch(
            "core.views_settings._helpers._update_user_attrs",
            autospec=True,
            return_value=(["fasgithubusername"], False),
        ):
            response, _client = self._post_socials(self._socials_user(), {"fasGitHubUsername": "alice-1"})

        self.assertEqual(
            self._assert_json(response, 200),
            {"ok": True, "changed": False, "skipped_fields": ["fasGitHubUsername"]},
        )

    def test_socials_apply_error_returns_internal_error_json(self):
        with patch("core.views_settings._helpers._update_user_attrs", autospec=True, side_effect=Exception("boom")):
            response, _client = self._post_socials(self._socials_user(), {"fasGitHubUsername": "alice-1"})

        self.assertEqual(
            self._assert_json(response, 500),
            {"ok": False, "error": "Failed to update socials due to an internal error."},
        )

    @override_settings(AUTH_RATE_LIMIT_SETTINGS_FREEIPA_WRITE_LIMIT=1)
    def test_socials_writes_draw_on_the_settings_write_budget(self):
        fu = self._socials_user()

        statuses = [
            self._post_socials(fu, {"fasGitHubUsername": handle})[0].status_code for handle in ("alice-1", "alice-2")
        ]

        self.assertEqual(statuses, [200, 429])

    @override_settings(SELF_SERVICE_ADDRESS_COUNTRY_ATTR="fasstatusnote")
    def test_socials_changes_are_blocked_without_a_country(self):
        fu = self._socials_user()
        fu._user_data.pop("fasstatusnote")

        response, client = self._post_socials(fu, {"fasGitHubUsername": "alice-1"})
        keys_request = self.factory.post("/api/v1/settings/keys", data={"fasGPGKeyId": "0123456789ABCDEF"})
        keys_request.user = self._auth_user()
        with patch_freeipa_users(fu):
            keys_response = settings_keys_api(keys_request)

        self.assertEqual(self._assert_json(response, 400), self._assert_json(keys_response, 400))
        client.user_mod.assert_not_called()

    def test_settings_tab_apis_reject_non_post(self):
        for view in (settings_profile_api, settings_emails_api, settings_keys_api, settings_socials_api):
            with self.subTest(view=view.__name__):
                req = self.factory.get("/api/v1/settings/")
                req.user = self._auth_user()
                payload = self._assert_json(view(req), 405)
                self.assertEqual(payload, {"ok": False, "error": "Method not allowed."})

    @patch("core.forms_selfservice.get_timezone_options", autospec=True, return_value=["UTC"])
    @patch("core.forms_selfservice.get_locale_options", autospec=True, return_value=["en-US"])
    def test_profile_api_apply_error_returns_internal_error_json(self, _mock_locales, _mock_tzs):
        fu = _DummyFreeIPAUser(
            first_name="Alice",
            last_name="User",
            email="alice@example.com",
            _user_data={
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
            },
        )
        self._seed_valid_country_code(fu)

        req = self.factory.post(
            "/api/v1/settings/profile",
            data={
                "givenname": "Alice",
                "sn": "User",
                "country_code": "US",
                "fasPronoun": "she/her",
                "fasLocale": "en-US",
                "fasTimezone": "UTC",
            },
        )
        req.user = self._auth_user()

        with patch_freeipa_users(fu):
            with patch(
                "core.views_settings.profile._update_user_attrs",
                autospec=True,
                side_effect=Exception("boom"),
            ):
                response = settings_profile_api(req)

        payload = self._assert_json(response, 500)
        self.assertEqual(
            payload,
            {"ok": False, "error": "Failed to update profile due to an internal error."},
        )

    @patch("core.forms_selfservice.get_timezone_options", autospec=True, return_value=["UTC"])
    @patch("core.forms_selfservice.get_locale_options", autospec=True, return_value=["en-US"])
    def test_profile_set_all_fas_fields(self, _mock_locales, _mock_tzs):
        fu = _DummyFreeIPAUser(
            first_name="",
            last_name="",
            email="",
            _user_data={},
        )
        self._seed_valid_country_code(fu)

        client = SimpleNamespace(user_mod=Mock())
        client.user_mod.side_effect = lambda _username, **kwargs: self._apply_user_mod_to_dummy(fu, kwargs)

        before = self._load_profile(fu)
        self.assertEqual(before.get("pronouns", ""), "")

        req = self.factory.post(
            "/api/v1/settings/profile",
            data={
                "givenname": "Alice",
                "sn": "User",
                "country_code": "US",
                "fasPronoun": "she/her",
                "fasLocale": "en-US",
                "fasTimezone": "UTC",
            },
        )
        request_with_session(req)
        req.user = self._auth_user()

        with patch_freeipa_users(fu):
            with patch("core.ipa_user_attrs.FreeIPAUser.get_client", autospec=True, return_value=client):
                resp = settings_profile_api(req)

        self.assertTrue(self._assert_json(resp, 200)["changed"])
        self._assert_user_mod_called_with_sets(
            client.user_mod,
            "alice",
            add={"fasPronoun=she/her"},
            set_={"fasLocale=en-US", "fasTimezone=UTC"},
            del_=set(),
            direct={
                "o_givenname": "Alice",
                "o_sn": "User",
                "o_cn": "Alice User",
            },
        )

        after = self._load_profile(fu)
        self.assertEqual(after.get("pronouns"), "she/her")
        self.assertEqual(after["fu"].full_name, "Alice User")

    @override_settings(SELF_SERVICE_ADDRESS_COUNTRY_ATTR="fasstatusnote")
    def test_profile_country_set_uses_configured_country_attr(self):
        fu = _DummyFreeIPAUser(
            first_name="Alice",
            last_name="User",
            email="alice@example.com",
            _user_data={
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
            },
        )

        client = SimpleNamespace(user_mod=Mock())
        client.user_mod.side_effect = lambda _username, **kwargs: self._apply_user_mod_to_dummy(fu, kwargs)

        req = self.factory.post(
            "/api/v1/settings/profile",
            data={
                "givenname": "Alice",
                "sn": "User",
                "country_code": "US",
                "fasPronoun": "",
                "fasLocale": "",
                "fasTimezone": "",
                "fasIsPrivate": "",
            },
        )
        request_with_session(req)
        req.user = self._auth_user("alice")

        with patch_freeipa_users(fu):
            with patch("core.ipa_user_attrs.FreeIPAUser.get_client", autospec=True, return_value=client):
                resp = settings_profile_api(req)

        self.assertTrue(self._assert_json(resp, 200)["changed"])
        self._assert_user_mod_called_with_sets(
            client.user_mod,
            "alice",
            set_={
                "fasstatusnote=US",
            },
            add=set(),
            del_=set(),
            direct={},
        )
        self.assertEqual((fu._user_data or {}).get("fasstatusnote"), ["US"])

    @override_settings(SELF_SERVICE_ADDRESS_COUNTRY_ATTR="fasstatusnote")
    def test_profile_api_reports_attrs_freeipa_refused_as_form_field_names(self):
        fu = _DummyFreeIPAUser(
            first_name="Alice",
            last_name="User",
            email="alice@example.com",
            _user_data={"givenname": ["Alice"], "sn": ["User"], "cn": ["Alice User"]},
        )

        req = self.factory.post(
            "/api/v1/settings/profile",
            data={
                "givenname": "Alice",
                "sn": "User",
                "country_code": "US",
                "fasPronoun": "she/her",
                "fasLocale": "",
                "fasTimezone": "",
            },
        )
        req.user = self._auth_user("alice")

        with (
            patch_freeipa_users(fu),
            patch(
                "core.views_settings.profile._update_user_attrs",
                autospec=True,
                return_value=(["fasstatusnote", "faspronoun"], False),
            ),
        ):
            resp = settings_profile_api(req)

        payload = self._assert_json(resp, 200)
        self.assertFalse(payload["changed"])
        self.assertCountEqual(payload["skipped_fields"], ["country_code", "fasPronoun"])

    @patch("core.forms_selfservice.get_timezone_options", autospec=True, return_value=["UTC"])
    @patch("core.forms_selfservice.get_locale_options", autospec=True, return_value=["en-US"])
    def test_profile_country_change_sends_user_country_changed_signal(self, _mock_locales, _mock_tzs):
        import importlib

        from core.models import IPAUser

        signal_module = importlib.import_module("core.signals")

        fu = _DummyFreeIPAUser(
            username="alice",
            first_name="Alice",
            last_name="User",
            email="alice@example.com",
            _user_data={
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
            },
        )
        self._seed_valid_country_code(fu, code="US")

        client = SimpleNamespace(user_mod=Mock())
        client.user_mod.side_effect = lambda _username, **kwargs: self._apply_user_mod_to_dummy(fu, kwargs)

        req = self.factory.post(
            "/api/v1/settings/profile",
            data={
                "givenname": "Alice",
                "sn": "User",
                "country_code": "FR",
                "fasPronoun": "",
                "fasLocale": "",
                "fasTimezone": "",
                "fasIsPrivate": "",
            },
        )
        request_with_session(req)
        req.user = self._auth_user("alice")

        with (
            patch_freeipa_users(fu),
            patch("core.ipa_user_attrs.FreeIPAUser.get_client", autospec=True, return_value=client),
            patch.object(signal_module.user_country_changed, "send", autospec=True) as send_mock,
            self.captureOnCommitCallbacks(execute=True),
        ):
            resp = settings_profile_api(req)

        self.assertTrue(self._assert_json(resp, 200)["changed"])
        send_mock.assert_called_once()
        kwargs = send_mock.call_args.kwargs
        self.assertEqual(kwargs.get("sender"), IPAUser)
        self.assertEqual(kwargs.get("username"), "alice")
        self.assertEqual(kwargs.get("old_country"), "US")
        self.assertEqual(kwargs.get("new_country"), "FR")
        self.assertEqual(kwargs.get("actor"), "alice")

    @patch("core.forms_selfservice.get_timezone_options", autospec=True, return_value=["UTC"])
    @patch("core.forms_selfservice.get_locale_options", autospec=True, return_value=["en-US"])
    def test_profile_first_country_assignment_sends_user_country_changed_signal(self, _mock_locales, _mock_tzs):
        import importlib

        from core.models import IPAUser

        signal_module = importlib.import_module("core.signals")
        fu = _DummyFreeIPAUser(
            username="alice",
            first_name="Alice",
            last_name="User",
            email="alice@example.com",
            _user_data={
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
            },
        )
        client = SimpleNamespace(user_mod=Mock())
        client.user_mod.side_effect = lambda _username, **kwargs: self._apply_user_mod_to_dummy(fu, kwargs)

        req = self.factory.post(
            "/api/v1/settings/profile",
            data={
                "givenname": "Alice",
                "sn": "User",
                "country_code": "SY",
                "fasPronoun": "",
                "fasLocale": "",
                "fasTimezone": "",
                "fasIsPrivate": "",
            },
        )
        request_with_session(req)
        req.user = self._auth_user("alice")

        with (
            patch_freeipa_users(fu),
            patch("core.ipa_user_attrs.FreeIPAUser.get_client", autospec=True, return_value=client),
            patch.object(signal_module.user_country_changed, "send", autospec=True) as send_mock,
            self.captureOnCommitCallbacks(execute=True),
        ):
            resp = settings_profile_api(req)

        self.assertTrue(self._assert_json(resp, 200)["changed"])
        send_mock.assert_called_once_with(
            sender=IPAUser,
            username="alice",
            old_country="",
            new_country="SY",
            actor="alice",
        )

    @patch("core.forms_selfservice.get_timezone_options", autospec=True, return_value=["UTC"])
    @patch("core.forms_selfservice.get_locale_options", autospec=True, return_value=["en-US"])
    def test_profile_country_change_does_not_write_membership_notes_inline(self, _mock_locales, _mock_tzs):
        import importlib

        from core.models import MembershipRequest, MembershipTypeCategory, Note

        signal_module = importlib.import_module("core.signals")

        MembershipTypeCategory.objects.update_or_create(
            pk="individual",
            defaults={"is_individual": True, "is_organization": False, "sort_order": 0},
        )
        ensure_membership_type("individual")
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
        )

        fu = _DummyFreeIPAUser(
            username="alice",
            first_name="Alice",
            last_name="User",
            email="alice@example.com",
            _user_data={
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
            },
        )
        self._seed_valid_country_code(fu, code="US")

        client = SimpleNamespace(user_mod=Mock())
        client.user_mod.side_effect = lambda _username, **kwargs: self._apply_user_mod_to_dummy(fu, kwargs)

        req = self.factory.post(
            "/api/v1/settings/profile",
            data={
                "givenname": "Alice",
                "sn": "User",
                "country_code": "FR",
                "fasPronoun": "",
                "fasLocale": "",
                "fasTimezone": "",
                "fasIsPrivate": "",
            },
        )
        request_with_session(req)
        req.user = self._auth_user("alice")

        with (
            patch_freeipa_users(fu),
            patch("core.ipa_user_attrs.FreeIPAUser.get_client", autospec=True, return_value=client),
            patch.object(signal_module.user_country_changed, "send", autospec=True) as send_mock,
            self.captureOnCommitCallbacks(execute=True),
        ):
            resp = settings_profile_api(req)

        self.assertTrue(self._assert_json(resp, 200)["changed"])
        send_mock.assert_called_once()
        self.assertEqual(Note.objects.filter(membership_request=membership_request).count(), 0)

    @override_settings(SELF_SERVICE_ADDRESS_COUNTRY_ATTR="fasstatusnote")
    def test_user_profile_detail_self_shows_danger_when_missing_country_code(self):
        fu = _DummyFreeIPAUser(
            username="alice",
            first_name="Alice",
            last_name="User",
            email="alice@example.com",
            _user_data={
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
                # Missing fasstatusnote -> no country
            },
        )

        req = self.factory.get("/user/alice/")
        request_with_session(req)
        req.user = self._auth_user("alice")

        with (
            patch_freeipa_users(fu),
            patch("core.views_users.FreeIPAGroup.all", autospec=True, return_value=[]),
            patch("core.views_users.has_enabled_agreements", autospec=True, return_value=False),
            patch(
                "core.views_users.membership_review_permissions",
                autospec=True,
                return_value={
                    "membership_can_view": False,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                },
            ),
        ):
            resp = user_profile_detail_api(req, "alice")

        self.assertEqual(resp.status_code, 200)
        payload = json.loads(resp.content)
        self.assertTrue(payload["summary"]["is_self"])
        required_action_ids = {action["id"] for action in payload["account_setup"]["required_actions"]}
        self.assertIn("country-code-missing-alert", required_action_ids)


    @patch("core.forms_selfservice.get_timezone_options", autospec=True, return_value=["UTC", "Europe/Paris"])
    @patch("core.forms_selfservice.get_locale_options", autospec=True, return_value=["en-US", "fr-FR"])
    def test_profile_edit_all_fas_fields(self, _mock_locales, _mock_tzs):
        fu = _DummyFreeIPAUser(
            first_name="Alice",
            last_name="User",
            email="alice@example.com",
            _user_data={
                "cn": ["Alice User"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "fasPronoun": ["she/her"],
                "fasLocale": ["en_US"],
                "fasTimezone": ["UTC"],
                "fasWebsiteUrl": ["https://old.example.com"],
                "fasRssUrl": ["https://old.example.com/rss.xml"],
                "fasIRCNick": ["irc://alice", "matrix://matrix.old/alice"],
                "fasGitHubUsername": ["alice-old"],
                "fasGitLabUsername": ["alice_old"],
                "fasIsPrivate": ["TRUE"],
            },
        )
        self._seed_valid_country_code(fu)

        client = SimpleNamespace(user_mod=Mock())
        client.user_mod.side_effect = lambda _username, **kwargs: self._apply_user_mod_to_dummy(fu, kwargs)

        before = self._load_profile(fu)
        self.assertIn("she/her", before.get("pronouns", ""))

        req = self.factory.post(
            "/api/v1/settings/profile",
            data={
                "givenname": "Alicia",
                "sn": "User",
                "country_code": "US",
                "fasPronoun": "they/them",
                "fasLocale": "fr-FR",
                "fasTimezone": "Europe/Paris",
            },
        )
        request_with_session(req)
        req.user = self._auth_user()

        with patch_freeipa_users(fu):
            with patch("core.ipa_user_attrs.FreeIPAUser.get_client", autospec=True, return_value=client):
                resp = settings_profile_api(req)

        self.assertTrue(self._assert_json(resp, 200)["changed"])
        self._assert_user_mod_called_with_sets(
            client.user_mod,
            "alice",
            add={"fasPronoun=they/them"},
            set_={"fasLocale=fr-FR", "fasTimezone=Europe/Paris"},
            del_={"fasPronoun=she/her"},
            direct={
                "o_givenname": "Alicia",
                "o_cn": "Alicia User",
            },
        )

        after = self._load_profile(fu)
        self.assertIn("they/them", after.get("pronouns", ""))
        self.assertEqual(after["fu"].full_name, "Alicia User")

    @patch("core.forms_selfservice.get_timezone_options", autospec=True, return_value=["UTC"])
    @patch("core.forms_selfservice.get_locale_options", autospec=True, return_value=["en-US"])
    def test_profile_save_does_not_clear_private_profile_when_toggle_moved(self, _mock_locales, _mock_tzs):
        fu = _DummyFreeIPAUser(
            first_name="Alice",
            last_name="User",
            email="alice@example.com",
            _user_data={
                "cn": ["Alice User"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "fasIsPrivate": ["TRUE"],
            },
        )
        self._seed_valid_country_code(fu)

        client = SimpleNamespace(user_mod=Mock())
        client.user_mod.side_effect = lambda _username, **kwargs: self._apply_user_mod_to_dummy(fu, kwargs)

        req = self.factory.post(
            "/api/v1/settings/profile",
            data={
                "givenname": "Alice",
                "sn": "User-Updated",
                "country_code": "US",
                "fasPronoun": "",
                "fasLocale": "",
                "fasTimezone": "",
            },
        )
        request_with_session(req)
        req.user = self._auth_user()

        with patch_freeipa_users(fu):
            with patch("core.ipa_user_attrs.FreeIPAUser.get_client", autospec=True, return_value=client):
                resp = settings_profile_api(req)

        self.assertTrue(self._assert_json(resp, 200)["changed"])
        self._assert_user_mod_called_with_sets(
            client.user_mod,
            "alice",
            add=set(),
            set_=set(),
            del_=set(),
            direct={
                "o_sn": "User-Updated",
                "o_cn": "Alice User-Updated",
            },
        )
        self.assertEqual((fu._user_data or {}).get("fasIsPrivate"), ["TRUE"])

    @patch("core.forms_selfservice.get_timezone_options", autospec=True, return_value=["UTC"])
    @patch("core.forms_selfservice.get_locale_options", autospec=True, return_value=["en_US"])
    def test_profile_clear_all_fas_fields(self, _mock_locales, _mock_tzs):
        fu = _DummyFreeIPAUser(
            first_name="Alice",
            last_name="User",
            email="alice@example.com",
            _user_data={
                "cn": ["Alice User"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "fasPronoun": ["she/her", "they/them"],
                "fasLocale": ["en_US"],
                "fasTimezone": ["UTC"],
                "fasWebsiteUrl": ["https://example.com"],
                "fasRssUrl": ["https://example.com/rss.xml"],
                "fasIRCNick": ["irc://alice", "matrix://matrix.example/alice"],
                "fasGitHubUsername": ["alice-1"],
                "fasGitLabUsername": ["alice_1"],
                "fasIsPrivate": ["TRUE"],
            },
        )
        self._seed_valid_country_code(fu)

        client = SimpleNamespace(user_mod=Mock())
        client.user_mod.side_effect = lambda _username, **kwargs: self._apply_user_mod_to_dummy(fu, kwargs)

        before = self._load_profile(fu)
        self.assertTrue(before.get("pronouns"))

        req = self.factory.post(
            "/api/v1/settings/profile",
            data={
                "givenname": "Alice",
                "sn": "User",
                "country_code": "US",
                "fasPronoun": "",
                "fasLocale": "",
                "fasTimezone": "",
            },
        )
        request_with_session(req)
        req.user = self._auth_user()

        with patch_freeipa_users(fu):
            with patch("core.ipa_user_attrs.FreeIPAUser.get_client", autospec=True, return_value=client):
                resp = settings_profile_api(req)

        self.assertTrue(self._assert_json(resp, 200)["changed"])
        self._assert_user_mod_called_with_sets(
            client.user_mod,
            "alice",
            add=set(),
            set_=set(),
            del_={"fasPronoun=she/her", "fasPronoun=they/them", "fasLocale=", "fasTimezone="},
        )

        after = self._load_profile(fu)
        self.assertEqual(after.get("pronouns", ""), "")

    def test_emails_set_edit_clear_fasrhbzemail(self):
        fu = _DummyFreeIPAUser(
            first_name="",
            last_name="",
            email="",
            _user_data={},
        )
        self._seed_valid_country_code(fu)
        client = SimpleNamespace(user_mod=Mock())
        client.user_mod.side_effect = lambda _username, **kwargs: self._apply_user_mod_to_dummy(fu, kwargs)

        self._load_profile(fu)

        # set
        req = self.factory.post(
            "/api/v1/settings/emails",
            data={
                "mail": "alice@example.com",
                "fasRHBZEmail": "alice@bugzilla.example",
            },
        )
        request_with_session(req)
        req.user = self._auth_user()

        with patch_freeipa_users(fu):
            with patch("core.ipa_user_attrs.FreeIPAUser.get_client", autospec=True, return_value=client):
                with patch("core.views_settings.email_validation.user_email_context", autospec=True, return_value={
                    "username": "alice",
                    "first_name": "Alice",
                    "last_name": "User",
                    "full_name": "Alice User",
                    "email": "alice@example.com",
                }):
                    with capture_sent_emails() as send_mock:
                        resp = settings_emails_api(req)

        self.assertEqual(
            self._assert_json(resp, 200),
            {"ok": True, "changed": False, "skipped_fields": [], "validation_sent": True},
        )
        # Email changes are deferred until validated; no direct FreeIPA updates here.
        client.user_mod.assert_not_called()
        self.assertEqual(send_mock.call_count, 2)

        after_set = self._load_profile(fu)
        self.assertEqual(after_set["fu"].email, "")

        # edit
        fu.email = "alice@example.com"
        fu._user_data = {
            "mail": ["alice@example.com"],
            "fasRHBZEmail": ["alice@bugzilla.example"],
        }
        self._seed_valid_country_code(fu)
        client.user_mod.reset_mock()

        req2 = self.factory.post(
            "/api/v1/settings/emails",
            data={
                "mail": "alice2@example.com",
                "fasRHBZEmail": "alice2@bugzilla.example",
            },
        )
        request_with_session(req2)
        req2.user = self._auth_user()

        with patch_freeipa_users(fu):
            with patch("core.ipa_user_attrs.FreeIPAUser.get_client", autospec=True, return_value=client):
                with patch("core.views_settings.email_validation.user_email_context", autospec=True, return_value={
                    "username": "alice",
                    "first_name": "Alice",
                    "last_name": "User",
                    "full_name": "Alice User",
                    "email": "alice@example.com",
                }):
                    with capture_sent_emails() as send_mock2:
                        resp2 = settings_emails_api(req2)

        self.assertTrue(self._assert_json(resp2, 200)["validation_sent"])
        client.user_mod.assert_not_called()
        self.assertEqual(send_mock2.call_count, 2)

        after_edit = self._load_profile(fu)
        # Still unchanged until validation.
        self.assertEqual(after_edit["fu"].email, "alice@example.com")

        # clear
        fu.email = "alice2@example.com"
        fu._user_data = {
            "mail": ["alice2@example.com"],
            "fasRHBZEmail": ["alice2@bugzilla.example"],
        }
        self._seed_valid_country_code(fu)
        client.user_mod.reset_mock()

        req3 = self.factory.post(
            "/api/v1/settings/emails",
            data={
                "mail": "alice2@example.com",
                "fasRHBZEmail": "",
            },
        )
        request_with_session(req3)
        req3.user = self._auth_user()

        with patch_freeipa_users(fu):
            with patch("core.ipa_user_attrs.FreeIPAUser.get_client", autospec=True, return_value=client):
                resp3 = settings_emails_api(req3)

        self.assertEqual(
            self._assert_json(resp3, 200),
            {"ok": True, "changed": True, "skipped_fields": [], "validation_sent": False},
        )
        call_args, call_kwargs = client.user_mod.call_args
        self.assertEqual(call_args[0], "alice")
        self.assertEqual(set(call_kwargs.get("o_delattr", []) or []), {"fasRHBZEmail="})

        after_clear = self._load_profile(fu)
        self.assertEqual(after_clear["fu"].email, "alice2@example.com")

    def test_keys_set_edit_clear_fas_keys(self):
        fu = _DummyFreeIPAUser(
            first_name="Alice",
            last_name="User",
            email="alice@example.com",
            _user_data={
                "fasGPGKeyId": [],
                "ipasshpubkey": [],
            },
        )
        self._seed_valid_country_code(fu)
        client = SimpleNamespace(user_mod=Mock())
        client.user_mod.side_effect = lambda _username, **kwargs: self._apply_user_mod_to_dummy(fu, kwargs)

        self._load_profile(fu)

        # set
        req = self.factory.post(
            "/api/v1/settings/keys",
            data={
                "fasGPGKeyId": "0123456789ABCDEF\nFEDCBA9876543210",
                "ipasshpubkey": "ssh-ed25519 AAAA alice@laptop\nssh-rsa AAAA alice@desktop",
            },
        )
        request_with_session(req)
        req.user = self._auth_user()

        with patch_freeipa_users(fu):
            with patch("core.ipa_user_attrs.FreeIPAUser.get_client", autospec=True, return_value=client):
                resp = settings_keys_api(req)

        self.assertTrue(self._assert_json(resp, 200)["changed"])
        self._assert_user_mod_called_with_sets(
            client.user_mod,
            "alice",
            add={
                "fasGPGKeyId=0123456789ABCDEF",
                "fasGPGKeyId=FEDCBA9876543210",
                "ipasshpubkey=ssh-ed25519 AAAA alice@laptop",
                "ipasshpubkey=ssh-rsa AAAA alice@desktop",
            },
            set_=set(),
            del_=set(),
        )

        self._load_profile(fu)

        # edit
        fu._user_data["fasGPGKeyId"] = ["0123456789ABCDEF", "FEDCBA9876543210"]
        fu._user_data["ipasshpubkey"] = ["ssh-ed25519 AAAA alice@laptop", "ssh-rsa AAAA alice@desktop"]
        client.user_mod.reset_mock()

        req2 = self.factory.post(
            "/api/v1/settings/keys",
            data={
                "fasGPGKeyId": "0123456789ABCDEF\nAAAAAAAAAAAAAAAA",
                "ipasshpubkey": "ssh-ed25519 AAAA alice@laptop\nssh-ed25519 AAAA alice@phone",
            },
        )
        request_with_session(req2)
        req2.user = self._auth_user()

        with patch_freeipa_users(fu):
            with patch("core.ipa_user_attrs.FreeIPAUser.get_client", autospec=True, return_value=client):
                resp2 = settings_keys_api(req2)

        self.assertTrue(self._assert_json(resp2, 200)["changed"])
        self._assert_user_mod_called_with_sets(
            client.user_mod,
            "alice",
            add={
                "fasGPGKeyId=AAAAAAAAAAAAAAAA",
                "ipasshpubkey=ssh-ed25519 AAAA alice@phone",
            },
            set_=set(),
            del_={
                "fasGPGKeyId=FEDCBA9876543210",
                "ipasshpubkey=ssh-rsa AAAA alice@desktop",
            },
        )

        self._load_profile(fu)

        # clear
        client.user_mod.reset_mock()
        req3 = self.factory.post(
            "/api/v1/settings/keys",
            data={
                "fasGPGKeyId": "",
                "ipasshpubkey": "",
            },
        )
        request_with_session(req3)
        req3.user = self._auth_user()

        with patch_freeipa_users(fu):
            with patch("core.ipa_user_attrs.FreeIPAUser.get_client", autospec=True, return_value=client):
                resp3 = settings_keys_api(req3)

        self.assertEqual(self._assert_json(resp3, 200), {"ok": True, "changed": True, "skipped_fields": []})
        call_args, call_kwargs = client.user_mod.call_args
        self.assertEqual(call_args[0], "alice")
        self.assertEqual(
            set(call_kwargs.get("o_delattr", []) or []),
            {
                "fasGPGKeyId=0123456789ABCDEF",
                "fasGPGKeyId=AAAAAAAAAAAAAAAA",
                "ipasshpubkey=ssh-ed25519 AAAA alice@laptop",
                "ipasshpubkey=ssh-ed25519 AAAA alice@phone",
            },
        )

        self._load_profile(fu)
