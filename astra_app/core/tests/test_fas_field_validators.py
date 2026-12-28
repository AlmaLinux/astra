"""Tests for shared FAS field validator functions.

These validators are used by both the admin IPAGroupForm and the frontend
GroupEditForm, so we test the standalone functions directly.
"""

from django import forms
from django.test import SimpleTestCase, TestCase, override_settings

from core.form_validators import (
    clean_fas_discussion_url_value,
    clean_fas_irc_channels_value,
    clean_fas_mailing_list_value,
    clean_fas_url_value,
)


class CleanFasUrlValueTests(TestCase):
    def test_valid_url_passes(self) -> None:
        result = clean_fas_url_value("https://example.org/group", field_label="FAS URL")
        assert result == "https://example.org/group"

    def test_none_returns_empty(self) -> None:
        assert clean_fas_url_value(None, field_label="FAS URL") == ""

    def test_invalid_scheme_raises(self) -> None:
        with self.assertRaises(forms.ValidationError):
            clean_fas_url_value("ftp://example.org", field_label="FAS URL")


class CleanFasDiscussionUrlValueTests(TestCase):
    def test_invalid_url_raises(self) -> None:
        with self.assertRaises(forms.ValidationError):
            clean_fas_discussion_url_value("not-a-url")


class CleanFasMailingListValueTests(TestCase):
    def test_valid_email_passes(self) -> None:
        result = clean_fas_mailing_list_value("group@lists.example.org")
        assert result == "group@lists.example.org"

    def test_empty_returns_empty(self) -> None:
        assert clean_fas_mailing_list_value("") == ""

    def test_invalid_email_raises(self) -> None:
        with self.assertRaises(forms.ValidationError):
            clean_fas_mailing_list_value("not-an-email")


_CHAT_NETWORKS = {
    "irc": {"default_server": "irc.libera.chat"},
    "matrix": {"default_server": "matrix.org"},
    "mattermost": {"default_server": "chat.almalinux.org", "default_team": "almalinux"},
}


@override_settings(CHAT_NETWORKS=_CHAT_NETWORKS)
class ChatChannelFormsTests(SimpleTestCase):
    def test_typed_channels_are_stored_in_one_form_that_saves_again_unchanged(self) -> None:
        for typed, stored in (
            ("#general:irc.libera.chat", "irc://#general"),
            ("#general:irc.oftc.net", "irc://irc.oftc.net/#general"),
            ("irc://irc.libera.chat/general", "irc://#general"),
            ("ircs://irc.oftc.net/general", "irc://irc.oftc.net/#general"),
            ("matrix://example.org/#general", "matrix://example.org/#general"),
            ("~general", "mattermost://channels/general"),
            ("~general:chat.almalinux.org", "mattermost://channels/general"),
            ("~general:chat.almalinux.org:infra", "mattermost://chat.almalinux.org/infra/channels/general"),
            ("~general:chat.example.org:infra", "mattermost://chat.example.org/infra/channels/general"),
            ("~general:chat.example.org:8065:infra", "mattermost://chat.example.org:8065/infra/channels/general"),
            (
                "mattermost://chat.example.org/infra/channels/~general",
                "mattermost://chat.example.org/infra/channels/general",
            ),
        ):
            with self.subTest(typed=typed):
                self.assertEqual(clean_fas_irc_channels_value(typed), [stored])
                self.assertEqual(clean_fas_irc_channels_value(stored), [stored])

    def test_channels_that_would_make_a_broken_link_are_refused_with_the_reason(self) -> None:
        for typed, reason in (
            ("general", "valid chat channel"),
            ("#", "valid IRC channel name"),
            ("#general:bad_server", "valid IRC server name"),
            ("irc://bad_server/general", "valid server name"),
            ("irc://irc.oftc.net/", "must start with #"),
            ("matrix://example.org/#no!such", "valid Matrix room alias"),
            ("~_general", "valid Mattermost channel name"),
            ("~general:chat.example.org", "require a team name"),
            ("~general:bad_server:infra", "valid Mattermost server name"),
            ("~general:chat.example.org:_infra", "valid Mattermost team name"),
            ("mattermost://chat.example.org/general", "must be like"),
            ("mattermost://bad_server/infra/channels/general", "valid Mattermost server name"),
            ("mattermost://chat.example.org/_infra/channels/general", "valid Mattermost team name"),
        ):
            with self.subTest(typed=typed), self.assertRaisesMessage(forms.ValidationError, reason):
                clean_fas_irc_channels_value(typed)


class CleanFasIrcChannelsValueTests(TestCase):
    @override_settings(
        CHAT_NETWORKS={
            "irc": {"default_server": "irc.libera.chat"},
            "matrix": {"default_server": "matrix.org"},
            "mattermost": {
                "default_server": "chat.almalinux.org",
                "default_team": "almalinux",
            },
        }
    )
    def test_irc_shorthand_url_is_accepted(self) -> None:
        result = clean_fas_irc_channels_value("irc://#general")

        assert result == ["irc://#general"]

    @override_settings(
        CHAT_NETWORKS={
            "irc": {"default_server": "irc.libera.chat"},
            "matrix": {"default_server": "matrix.org"},
            "mattermost": {
                "default_server": "chat.almalinux.org",
                "default_team": "almalinux",
            },
        }
    )
    def test_matrix_shorthand_url_is_accepted(self) -> None:
        result = clean_fas_irc_channels_value("matrix:/#general")

        assert result == ["matrix://#general"]

    @override_settings(
        CHAT_NETWORKS={
            "irc": {"default_server": "irc.libera.chat"},
            "matrix": {"default_server": "matrix.org"},
            "mattermost": {
                "default_server": "chat.almalinux.org",
                "default_team": "almalinux",
            },
        }
    )
    def test_mattermost_shorthand_url_is_accepted(self) -> None:
        result = clean_fas_irc_channels_value("mattermost://channels/general")

        assert result == ["mattermost://channels/general"]

    @override_settings(
        CHAT_NETWORKS={
            "irc": {"default_server": "irc.libera.chat"},
            "matrix": {"default_server": "matrix.org"},
            "mattermost": {
                "default_server": "chat.almalinux.org",
                "default_team": "almalinux",
            },
        }
    )
    def test_mattermost_shorthand_url_with_extra_segments_is_rejected(self) -> None:
        with self.assertRaises(forms.ValidationError):
            clean_fas_irc_channels_value("mattermost://channels/general/extra")

    def test_empty_returns_empty_list(self) -> None:
        assert clean_fas_irc_channels_value("") == []

    def test_multiline_input(self) -> None:
        result = clean_fas_irc_channels_value("#a\n#b\n#c")
        assert isinstance(result, list)
        assert len(result) == 3

    def test_invalid_channel_raises(self) -> None:
        # A channel name exceeding max_item_len should raise
        with self.assertRaises(forms.ValidationError):
            clean_fas_irc_channels_value("x" * 200)
