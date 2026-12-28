
from unittest.mock import Mock, patch

from django.test import TestCase

from core import ipa_user_attrs


class UpdateUserAttrsTests(TestCase):
    def test_name_changes_update_derived_name_fields_and_initials(self) -> None:
        client = Mock()

        existing = Mock()
        existing.first_name = "Alice"
        existing.last_name = "User"

        with patch("core.ipa_user_attrs.FreeIPAUser.get_client", return_value=client, autospec=True):
            with patch("core.ipa_user_attrs.invalidate_user_cache", autospec=True):
                with patch("core.ipa_user_attrs.invalidate_users_list_cache", autospec=True):
                    with patch("core.ipa_user_attrs.FreeIPAUser.get", return_value=existing, autospec=True):
                        skipped, applied = ipa_user_attrs._update_user_attrs(
                            "alice",
                            direct_updates={"o_givenname": "Bob"},
                        )

        self.assertEqual(skipped, [])
        self.assertTrue(applied)

        _, kwargs = client.user_mod.call_args
        self.assertEqual(kwargs.get("o_givenname"), "Bob")
        self.assertEqual(kwargs.get("o_cn"), "Bob User")
        self.assertEqual(kwargs.get("o_gecos"), "Bob User")
        self.assertEqual(kwargs.get("o_displayname"), "Bob User")
        self.assertEqual(kwargs.get("o_initials"), "BU")

    def test_derived_name_fields_are_trimmed_and_fall_back_to_username(self) -> None:
        existing = Mock()
        existing.first_name = "Alice"
        existing.last_name = ""

        for direct_updates, expected_name in (
            ({"o_givenname": "Bob"}, "Bob"),
            ({"o_givenname": "", "o_sn": ""}, "alice"),
        ):
            with self.subTest(direct_updates=direct_updates):
                client = Mock()
                with (
                    patch("core.ipa_user_attrs.FreeIPAUser.get_client", return_value=client, autospec=True),
                    patch("core.ipa_user_attrs.invalidate_user_cache", autospec=True),
                    patch("core.ipa_user_attrs.invalidate_users_list_cache", autospec=True),
                    patch("core.ipa_user_attrs.FreeIPAUser.get", return_value=existing, autospec=True),
                ):
                    ipa_user_attrs._update_user_attrs("alice", direct_updates=direct_updates)

                _, kwargs = client.user_mod.call_args
                self.assertEqual(kwargs.get("o_cn"), expected_name)
                self.assertEqual(kwargs.get("o_gecos"), expected_name)
                self.assertEqual(kwargs.get("o_displayname"), expected_name)

    def test_skips_not_allowed_attribute_and_retries(self):
        client = Mock()
        # First call fails due to attr not allowed, second call succeeds.
        client.user_mod.side_effect = [Exception("attribute 'fasNotAllowed' not allowed"), None]

        with patch("core.ipa_user_attrs.FreeIPAUser.get_client", return_value=client, autospec=True):
            with patch("core.ipa_user_attrs.invalidate_user_cache", autospec=True):
                with patch("core.ipa_user_attrs.invalidate_users_list_cache", autospec=True):
                    with patch("core.ipa_user_attrs.FreeIPAUser.get", autospec=True):
                        skipped, applied = ipa_user_attrs._update_user_attrs(
                            "alice",
                            setattrs=["fasNotAllowed=alice:example.org", "fasLocale=en_US"],
                        )

        self.assertEqual(skipped, ["fasNotAllowed"])
        self.assertTrue(applied)
        self.assertEqual(client.user_mod.call_count, 2)

        # Second call should not include the disallowed attribute.
        _, kwargs = client.user_mod.call_args
        self.assertIn("o_setattr", kwargs)
        self.assertEqual(kwargs["o_setattr"], ["fasLocale=en_US"])

    def test_only_disallowed_attrs_returns_not_applied(self):
        client = Mock()
        client.user_mod.side_effect = [Exception("attribute fasNotAllowed not allowed")]

        with patch("core.ipa_user_attrs.FreeIPAUser.get_client", return_value=client, autospec=True):
            with patch("core.ipa_user_attrs.invalidate_user_cache", autospec=True):
                with patch("core.ipa_user_attrs.invalidate_users_list_cache", autospec=True):
                    with patch("core.ipa_user_attrs.FreeIPAUser.get", autospec=True):
                        skipped, applied = ipa_user_attrs._update_user_attrs(
                            "alice",
                            setattrs=["fasNotAllowed=alice:example.org"],
                        )

        self.assertEqual(skipped, ["fasNotAllowed"])
        self.assertFalse(applied)
        self.assertEqual(client.user_mod.call_count, 1)

    def test_a_rejection_that_dropping_attributes_cannot_fix_is_an_error(self) -> None:
        setattrs = [f"attr{number}=x" for number in range(6)]
        for case, rejected, calls in (
            ("an attribute that was not sent", ["mailAlternate"], 1),
            ("one attribute after another", [f"attr{number}" for number in range(6)], 5),
        ):
            with self.subTest(case=case):
                client = Mock()
                client.user_mod.side_effect = [Exception(f"attribute '{attr}' not allowed") for attr in rejected]

                with (
                    patch("core.ipa_user_attrs.FreeIPAUser.get_client", return_value=client, autospec=True),
                    self.assertRaisesMessage(Exception, "not allowed"),
                ):
                    ipa_user_attrs._update_user_attrs("alice", setattrs=setattrs)

                self.assertEqual(client.user_mod.call_count, calls)

    def test_multivalued_changes_accept_a_current_value_that_is_no_list(self) -> None:
        for current, new, added, removed in (
            ("alice:irc", ["alice:irc"], [], []),
            (None, ["alice:irc"], ["fasIRCNick=alice:irc"], []),
            ("old", [], [], ["fasIRCNick=old"]),
        ):
            with self.subTest(current=current, new=new):
                addattrs: list[str] = []
                delattrs: list[str] = []

                ipa_user_attrs._add_change_list_setattr(
                    addattrs=addattrs,
                    setattrs=[],
                    delattrs=delattrs,
                    attr="fasIRCNick",
                    current_values=current,
                    new_values=new,
                )

                self.assertEqual((addattrs, delattrs), (added, removed))

    def test_internal_error_clear_with_other_updates_falls_back_to_setattr(self):
        client = Mock()
        # First call triggers internal error (FreeIPA bug when clearing via delattr), second call succeeds.
        client.user_mod.side_effect = [Exception("an internal error has occurred"), None]

        with patch("core.ipa_user_attrs.FreeIPAUser.get_client", return_value=client, autospec=True):
            with patch("core.ipa_user_attrs.invalidate_user_cache", autospec=True):
                with patch("core.ipa_user_attrs.invalidate_users_list_cache", autospec=True):
                    with patch("core.ipa_user_attrs.FreeIPAUser.get", autospec=True):
                        skipped, applied = ipa_user_attrs._update_user_attrs(
                            "alice",
                            setattrs=["fasTimezone=UTC"],
                            delattrs=["fasGitHubUsername="],
                        )

        self.assertEqual(skipped, [])
        self.assertTrue(applied)
        self.assertEqual(client.user_mod.call_count, 2)

        # Second call should have converted the clear into a setattr clear, keeping the other setattr.
        _args, kwargs = client.user_mod.call_args
        self.assertNotIn("o_delattr", kwargs)
        self.assertIn("o_setattr", kwargs)
        self.assertEqual(sorted(kwargs["o_setattr"]), sorted(["fasTimezone=UTC", "fasGitHubUsername="]))

    def test_unexpected_user_mod_failure_logs_exception_fields(self) -> None:
        client = Mock()
        error = RuntimeError("an internal error has occurred")
        client.user_mod.side_effect = [error]

        with (
            patch("core.ipa_user_attrs.FreeIPAUser.get_client", return_value=client, autospec=True),
            patch("core.ipa_user_attrs.invalidate_user_cache", autospec=True),
            patch("core.ipa_user_attrs.invalidate_users_list_cache", autospec=True),
            patch("core.ipa_user_attrs.FreeIPAUser.get", autospec=True),
            patch("core.ipa_user_attrs.logger") as logger,
            # The retry wrapper is the single place FreeIPA failures are logged.
            patch("core.freeipa.client.logger") as client_logger,
        ):
            with self.assertRaises(RuntimeError):
                ipa_user_attrs._update_user_attrs(
                    "alice",
                    setattrs=["fasTimezone=UTC"],
                    delattrs=["fasGitHubUsername=oldhandle"],
                )

        self.assertTrue(logger.warning.called)
        _args, warning_kwargs = logger.warning.call_args
        self.assertIn("extra", warning_kwargs)
        self.assertEqual(
            warning_kwargs["extra"],
            {
                "error_type": "RuntimeError",
                "error_message": "an internal error has occurred",
                "error_repr": "RuntimeError('an internal error has occurred')",
                "error_args": "('an internal error has occurred',)",
            },
        )

        self.assertFalse(logger.exception.called)
        self.assertTrue(client_logger.exception.called)
        _args, exception_kwargs = client_logger.exception.call_args
        self.assertIn("extra", exception_kwargs)
        self.assertEqual(exception_kwargs["extra"], warning_kwargs["extra"])
