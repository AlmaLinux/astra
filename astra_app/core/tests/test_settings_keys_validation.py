"""Keys are checked in the form, so a bad one is named instead of ending in an internal error."""

import logging
from typing import override
from unittest.mock import patch

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from python_freeipa import exceptions

from core.forms_selfservice import KeysForm
from core.freeipa.user import FreeIPAUser
from core.tests.test_views_selfservice_otp import FREEIPA_TEST_SETTINGS, _SettingsRequestMixin
from core.tests.utils_test_data import patch_freeipa_users, ssh_public_key
from core.views_settings.profile import settings_keys_api

_NOT_A_KEY = "Key {} isn't an SSH public key. It should start with ssh-ed25519, ssh-rsa or ecdsa-."


def _errors(field: str, value: str) -> list[str]:
    return list(KeysForm({field: value}).errors.get(field, []))


class KeysFormTests(SimpleTestCase):
    def test_accepts_every_form_of_key_freeipa_accepts(self) -> None:
        for name, key in {
            "ed25519": ssh_public_key("alice@laptop"),
            "no comment": ssh_public_key(),
            "rsa": ssh_public_key(key_type="ssh-rsa"),
            "ecdsa": ssh_public_key(key_type="ecdsa-sha2-nistp256"),
            "security key": ssh_public_key(key_type="sk-ssh-ed25519@openssh.com"),
            "ecdsa security key": ssh_public_key(key_type="sk-ecdsa-sha2-nistp256@openssh.com"),
            "certificate": ssh_public_key(key_type="ssh-rsa-cert-v01@openssh.com"),
            "dss": ssh_public_key(key_type="ssh-dss"),
            "comment with spaces": ssh_public_key("Alice's work laptop"),
            "options": f'no-pty,from="10.0.0.1,10.0.0.2",command="echo \\"hi\\"" {ssh_public_key("alice")}',
            "tabs": ssh_public_key("alice").replace(" ", "\t ", 1).replace("\t ", " \t", 1),
            "bare blob": ssh_public_key().split()[1],
        }.items():
            with self.subTest(name):
                self.assertEqual(_errors("ipasshpubkey", key), [])

    def test_names_the_first_key_that_is_not_one(self) -> None:
        good = ssh_public_key("alice")
        key_type, blob = good.split()[:2]
        for name, bad in {
            "text": "my laptop key",
            "private key": "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n-----END OPENSSH PRIVATE KEY-----",
            "type alone": key_type,
            "another type than the key's": f"ssh-rsa {blob}",
            "cut off": f"{key_type} {blob[:5]}",
            "unfinished option": f'command="x {good}',
        }.items():
            with self.subTest(name):
                self.assertEqual(_errors("ipasshpubkey", f"{good}\n\n{bad}\n{bad}"), [_NOT_A_KEY.format(2)])

    def test_gpg_ids_are_hexadecimal(self) -> None:
        self.assertEqual(_errors("fasGPGKeyId", "0123456789ABCDEF\nfedcba9876543210"), [])
        for value in ("0x0123456789ABCDEF", "0123456789ABCDEFG", "0123456789ABCDEF, my other key id"):
            with self.subTest(value=value):
                self.assertEqual(_errors("fasGPGKeyId", value), ["Use only 0-9 and A-F."])


@override_settings(**FREEIPA_TEST_SETTINGS)
class KeysRefusalTests(_SettingsRequestMixin, TestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self.stored = ssh_public_key("stored-comment")
        user = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "fasstatusnote": ["US"], "ipasshpubkey": [self.stored]},
        )
        patcher = patch_freeipa_users(user)
        patcher.__enter__()
        self.addCleanup(patcher.__exit__, None, None, None)

    def _save(self, *keys: str, error: Exception):
        with patch("core.views_settings._helpers._update_user_attrs", autospec=True, side_effect=error):
            return settings_keys_api(self._post({"fasGPGKeyId": "", "ipasshpubkey": "\n".join(keys)}))

    def test_the_refused_lines_are_given_so_only_their_rows_are_marked(self) -> None:
        good = ssh_public_key("good")
        for keys, expected in (
            ({"ipasshpubkey": f"{good}\n\nmy laptop key\n{good}"}, {"ipasshpubkey": [1]}),
            # Commas separate GPG IDs, so a line is refused when any of its parts is.
            ({"fasGPGKeyId": "0123456789ABCDEF\n0123456789ABCDEF, nope\n0123"}, {"fasGPGKeyId": [1, 2]}),
        ):
            with self.subTest(keys=keys):
                response = settings_keys_api(self._post({"fasGPGKeyId": "", "ipasshpubkey": "", **keys}))

                self.assertEqual(self._json(response)["refused_lines"], expected)

        refusal = exceptions.ValidationError("invalid 'sshpubkey': invalid SSH public key", 3009)
        response = self._save(self.stored, ssh_public_key("new"), error=refusal)

        self.assertEqual(self._json(response)["refused_lines"], {"ipasshpubkey": [1]})

    def test_a_key_freeipa_refuses_is_named(self) -> None:
        refusal = exceptions.ValidationError("invalid 'sshpubkey': invalid SSH public key", 3009)
        for keys, expected in (
            ((self.stored, ssh_public_key("new")), "FreeIPA refused key 2."),
            ((ssh_public_key("one"), self.stored, ssh_public_key("two")), "FreeIPA refused one of keys 1, 3."),
        ):
            with self.subTest(expected=expected):
                response = self._save(*keys, error=refusal)

                self.assertEqual(response.status_code, 400)
                self.assertEqual(self._json(response)["errors"], {"ipasshpubkey": [expected]})

    def test_other_failures_are_still_internal_errors(self) -> None:
        response = self._save(self.stored, ssh_public_key("new"), error=exceptions.FreeIPAError("boom", 1))

        self.assertEqual(response.status_code, 500)

    def test_refused_keys_are_not_logged(self) -> None:
        with (
            patch("core.views_settings._helpers._update_user_attrs", autospec=True) as update,
            self.assertLogs("core", level=logging.DEBUG) as logs,
        ):
            response = settings_keys_api(
                self._post({"fasGPGKeyId": "KEYTEXT-GPG", "ipasshpubkey": "KEYTEXT-pasted private key"})
            )

        self.assertEqual(response.status_code, 400)
        update.assert_not_called()
        self.assertNotIn("KEYTEXT", " ".join(f"{record.getMessage()} {vars(record)}" for record in logs.records))
