
from django.test import SimpleTestCase, override_settings

from core.forms_selfservice import ProfileForm, SocialsForm


class ProfileFormValidationTests(SimpleTestCase):
    def test_country_code_rejects_invalid_alpha2(self):
        form = ProfileForm(
            data={
                "givenname": "Alice",
                "sn": "User",
                "country_code": "ZZZ",
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("country_code", form.errors)

    def test_country_code_is_required(self):
        form = ProfileForm(
            data={
                "givenname": "Alice",
                "sn": "User",
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("country_code", form.errors)

    def test_timezone_accepts_valid_iana_timezone(self):
        form = ProfileForm(
            data={
                "givenname": "Alice",
                "sn": "User",
                "country_code": "US",
                "fasTimezone": "UTC",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["fasTimezone"], "UTC")

    def test_timezone_rejects_invalid_timezone(self):
        form = ProfileForm(
            data={
                "givenname": "Alice",
                "sn": "User",
                "country_code": "US",
                "fasTimezone": "Not/AZone",
            }
        )
        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors["fasTimezone"], ["Choose a timezone from the list, such as Europe/Madrid."])

    def test_locale_and_pronouns_are_refused_when_freeipa_would_not_take_them(self):
        base = {"givenname": "Alice", "sn": "User", "country_code": "US"}
        for field, value, error in (
            ("fasPronoun", "they, " + "x" * 65, "Invalid Pronouns: each value must be at most 64 characters"),
            ("fasLocale", "klingon-empire", "Locale must be a valid locale short-code"),
            ("fasLocale", "en-" + "x" * 64, "Locale must be at most 64 characters"),
        ):
            with self.subTest(error=error):
                form = ProfileForm(data=base | {field: value})
                self.assertEqual(form.errors.get(field), [error])

    def test_names_reject_characters_that_make_lures(self):
        # Names are echoed in validation mail sent to addresses the user picks.
        for field in ("givenname", "sn"):
            for name in ("Visit https://evil.example", "bob@evil.example", "<b>Bob</b>"):
                with self.subTest(field=field, name=name):
                    form = ProfileForm(data={"givenname": "Alice", "sn": "User", "country_code": "US", field: name})
                    self.assertFalse(form.is_valid())
                    self.assertIn(field, form.errors)


class SocialsFormValidationTests(SimpleTestCase):
    def test_github_username_strips_at_and_validates(self):
        form = SocialsForm(data={"fasGitHubUsername": "@octocat"})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["fasGitHubUsername"], "octocat")

    def test_github_username_rejects_invalid(self):
        form = SocialsForm(data={"fasGitHubUsername": "-bad-"})
        self.assertFalse(form.is_valid())
        self.assertIn("fasGitHubUsername", form.errors)

    def test_github_username_accepts_profile_url_and_normalizes_handle(self):
        for value in ("https://github.com/octo-cat/?tab=repositories", "www.github.com/octo-cat"):
            with self.subTest(value=value):
                form = SocialsForm(data={"fasGitHubUsername": value})
                self.assertTrue(form.is_valid(), form.errors)
                self.assertEqual(form.cleaned_data["fasGitHubUsername"], "octo-cat")

    def test_github_username_refuses_an_address_that_names_nobody(self):
        form = SocialsForm(data={"fasGitHubUsername": "https://github.com/"})
        self.assertFalse(form.is_valid())
        self.assertIn("fasGitHubUsername", form.errors)

    def test_gitlab_username_strips_at_and_validates(self):
        form = SocialsForm(data={"fasGitLabUsername": "@good.name"})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["fasGitLabUsername"], "good.name")

    def test_gitlab_username_accepts_profile_url_and_normalizes_handle(self):
        form = SocialsForm(data={"fasGitLabUsername": "https://gitlab.com/good.name/-/projects"})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["fasGitLabUsername"], "good.name")

    def test_chat_nick_accepts_matrix_url_forms_and_keeps_scheme(self):
        form = SocialsForm(data={"fasIRCNick": "matrix://matrix.example/alice\nmatrix://bob"})
        self.assertTrue(form.is_valid(), form.errors)

        # Noggin stores chat nicks as URLs that include the scheme (irc/matrix).
        # This ensures we can render correct links later.
        cleaned = form.cleaned_data["fasIRCNick"].splitlines()
        self.assertIn("matrix://matrix.example/alice", cleaned)
        self.assertIn("matrix://bob", cleaned)

    def test_chat_nick_accepts_mattermost_url_forms_and_keeps_scheme(self):
        form = SocialsForm(
            data={
                "fasIRCNick": "mattermost://chat.almalinux.org/almalinux/alice\nmattermost://bob\nmattermost://alex.iribarren",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)

        cleaned = form.cleaned_data["fasIRCNick"].splitlines()
        self.assertIn("mattermost://chat.almalinux.org/almalinux/alice", cleaned)
        self.assertIn("mattermost://bob", cleaned)
        self.assertIn("mattermost://alex.iribarren", cleaned)

    def test_chat_nick_rejects_mattermost_custom_server_without_team(self):
        form = SocialsForm(data={"fasIRCNick": "mattermost://chat.example.org/alice"})
        self.assertFalse(form.is_valid())
        self.assertIn("fasIRCNick", form.errors)
        self.assertIn("team", " ".join(form.errors["fasIRCNick"]).lower())

    def test_website_url_requires_http_or_https(self):
        for url in ("ftp://example.org", "https:///path-without-host", f"https://example.org/{'a' * 240}"):
            with self.subTest(url=url[:40]):
                form = SocialsForm(data={"fasWebsiteUrl": url})
                self.assertFalse(form.is_valid())
                self.assertIn("fasWebsiteUrl", form.errors)

    def test_website_url_accepts_multiple_lines_and_commas(self):
        form = SocialsForm(data={"fasWebsiteUrl": "https://example.org, https://example.com\nhttps://example.net"})
        self.assertTrue(form.is_valid(), form.errors)

    def test_irc_nick_accepts_nick_and_nick_server(self):
        form = SocialsForm(data={"fasIRCNick": "nick\nnick:irc.example.org"})
        self.assertTrue(form.is_valid(), form.errors)

    @override_settings(
        CHAT_NETWORKS={
            "irc": {"default_server": "irc.libera.chat"},
            "matrix": {"default_server": "matrix.org"},
            "mattermost": {"default_server": "chat.almalinux.org", "default_team": "almalinux"},
        }
    )
    def test_typed_chat_nicks_are_stored_in_one_form_that_saves_again_unchanged(self):
        for typed, stored in (
            ("@alice", "irc://alice"),
            ("alice@irc.oftc.net", "irc://irc.oftc.net/alice"),
            ("irc:#alice", "irc://alice"),
            ("@alice:example.org", "matrix://example.org/alice"),
            ("matrix://example.org/#alice", "matrix://example.org/alice"),
            ("@alice:chat.example.org:infra", "mattermost://chat.example.org/infra/alice"),
            ("@alice:chat.example.org:8065:infra", "mattermost://chat.example.org:8065/infra/alice"),
            ("mattermost://chat.almalinux.org/alice", "mattermost://chat.almalinux.org/almalinux/alice"),
            ("mattermost://chat.example.org/infra/messages/@alice", "mattermost://chat.example.org/infra/alice"),
        ):
            with self.subTest(typed=typed):
                for value in (typed, stored):
                    form = SocialsForm(data={"fasIRCNick": value})
                    self.assertTrue(form.is_valid(), form.errors)
                    self.assertEqual(form.cleaned_data["fasIRCNick"], stored)

    def test_chat_nicks_that_would_make_a_broken_link_are_refused_with_the_reason(self):
        for typed, reason in (
            ("1alice", "valid IRC nickname"),
            ("alice:bad_server", "valid IRC server name"),
            ("@al!ce:example.org", "valid Matrix username"),
            ("@alice:bad_server", "valid Matrix server name"),
            ("mattermost://_alice", "valid Mattermost username"),
            ("mattermost://bad_server/infra/alice", "valid Mattermost server name"),
            ("mattermost://chat.example.org/_infra/alice", "valid Mattermost team name"),
            ("a" * 65, "at most 64 characters"),
        ):
            with self.subTest(typed=typed):
                form = SocialsForm(data={"fasIRCNick": typed})
                self.assertFalse(form.is_valid())
                self.assertIn(reason, " ".join(form.errors["fasIRCNick"]))

    def test_irc_nick_accepts_irc_url_forms(self):
        form = SocialsForm(data={"fasIRCNick": "irc://irc.example.org/nick"})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["fasIRCNick"].strip(), "irc://irc.example.org/nick")
