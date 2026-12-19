import base64
import copy
import hashlib
import importlib.util
import io
import json
import random
from collections.abc import Callable
from contextlib import redirect_stdout
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.test import SimpleTestCase

from core.models import Ballot
from core.tokens import election_chain_anchor_hash, election_chain_next_hash, election_genesis_chain_hash

_STATIC_DIR = Path(__file__).resolve().parents[1] / "static"
ELECTION_ID = 7
_HOST = "rekor.example"


def _load_script_module(*, name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module spec for {path}")

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _canonical(*, event_type: str, payload: dict[str, Any], election_id: int = ELECTION_ID) -> bytes:
    """The message the server signs (core.elections_timestamping.get_canonical_bytes), spelled out."""
    message = {"election_id": election_id, "event_type": event_type, "payload": payload}
    return json.dumps(message, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _digest(*, event_type: str, payload: dict[str, Any], election_id: int = ELECTION_ID) -> str:
    return hashlib.sha256(_canonical(event_type=event_type, payload=payload, election_id=election_id)).hexdigest()


class _Signer:
    """A throwaway Rekor signing key with the two forms the verifiers see: PEM and DER fingerprint."""

    def __init__(self) -> None:
        public_key = ec.generate_private_key(ec.SECP256R1()).public_key()
        self.pem = public_key.public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        ).decode("ascii")
        der = public_key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        self.fingerprint = hashlib.sha256(der).hexdigest()


def _rekor_entry(*, digest: str, signer: _Signer) -> dict[str, Any]:
    body = {
        "kind": "hashedrekord",
        "spec": {
            "data": {"hash": {"algorithm": "sha256", "value": digest}},
            "signature": {
                "content": "c2ln",
                "publicKey": {"content": base64.b64encode(signer.pem.encode()).decode("ascii")},
            },
        },
    }
    return {"uuid-1": {"integratedTime": 1_767_323_047, "body": base64.b64encode(json.dumps(body).encode()).decode()}}


def _attested(*, event_type: str, payload: dict[str, Any], attested: bool = True) -> dict[str, Any]:
    event: dict[str, Any] = {"timestamp": "2026-12-19", "event_type": event_type, "payload": payload}
    if attested:
        event["timestamping"] = {
            "version": 1,
            "rekor_log_id": f"uuid-{event_type}",
            "rekor_entry_url": f"https://{_HOST}/api/v1/log/entries/uuid-{event_type}",
            "message_digest_hex": _digest(event_type=event_type, payload=payload),
            "canonical_message_version": 2,
        }
    return event


def _manifest(*, election_id: int = ELECTION_ID, usernames: tuple[str, ...] = ("alice", "bob")) -> dict[str, Any]:
    return {
        "version": 1,
        "election_id": election_id,
        "number_of_seats": 1,
        "quorum": 10,
        "tally_rule": {"algorithm": "Meek STV"},
        "candidates": [
            {"id": index, "freeipa_username": username, "tiebreak_uuid": f"uuid-{index}"}
            for index, username in enumerate(usernames, start=1)
        ],
        "exclusion_groups": [],
    }


def _manifest_sha256(manifest: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class Published:
    """A consistent pair of public files for one election, plus the receipt of its first ballot."""

    def __init__(self, *, version: int = 2, signer: _Signer | None = None, checkpoint_after: int | None = None) -> None:
        self.signer = signer
        self.manifest = _manifest()
        if version == 2:
            digest = _manifest_sha256(self.manifest)
            self.genesis = election_chain_anchor_hash(election_id=ELECTION_ID, config_manifest_sha256=digest)
        else:
            self.genesis = election_genesis_chain_hash(ELECTION_ID)

        self.ballots: list[dict[str, Any]] = []
        previous = self.genesis
        for index, ranking in enumerate((["bob", "alice"], ["alice"], ["bob"]), start=1):
            ballot_hash = Ballot.compute_hash(
                election_id=ELECTION_ID, credential_public_id=f"cred-{index}", ranking=[index], weight=index, nonce="0" * 32
            )
            chain_hash = election_chain_next_hash(previous_chain_hash=previous, ballot_hash=ballot_hash)
            self.ballots.append(
                {
                    "ranking": ranking,
                    "weight": index,
                    "ballot_hash": ballot_hash,
                    "is_counted": True,
                    "chain_hash": chain_hash,
                    "previous_chain_hash": previous,
                    "superseded_by": None,
                }
            )
            previous = chain_hash
        self.head = previous

        started: dict[str, Any] = {"genesis_chain_hash": self.genesis, "candidates": []}
        if version == 2:
            started |= {
                "chain_version": 2,
                "config_manifest": self.manifest,
                "config_manifest_sha256": _manifest_sha256(self.manifest),
            }
        if signer is not None:
            started["rekor_signer_public_key"] = signer.pem
        events = [_attested(event_type="election_started", payload=started)]
        if checkpoint_after is not None:
            events.append(
                _attested(
                    event_type="chain_head_checkpoint", payload={"chain_head": self.ballots[checkpoint_after]["chain_hash"]}
                )
            )
        events.append(_attested(event_type="election_closed", payload={"chain_head": self.head}))

        root = {
            "election_id": ELECTION_ID,
            "chain_version": version,
            "chain_root_kind": "config_anchor_v2" if version == 2 else "legacy_genesis",
            "genesis_hash": self.genesis,
            "chain_head": self.head,
            "published_at": "2026-12-19T12:00:00Z",
        }
        election: dict[str, Any] = {"id": ELECTION_ID, "number_of_seats": 1, "quorum": 10, "exclusion_groups": []}
        if version == 2:
            election |= {"config_manifest": self.manifest, "config_manifest_sha256": _manifest_sha256(self.manifest)}
        self.audit: dict[str, Any] = {**root, "algorithm": {}, "election": election, "audit_log": events}
        self.export: dict[str, Any] = {**root, "ballots": self.ballots}

    def event(self, event_type: str) -> dict[str, Any]:
        return next(event for event in self.audit["audit_log"] if event["event_type"] == event_type)

    def restamp(self, event_type: str) -> None:
        """Make an edited event's digest match again, as an attacker who recomputes it would."""
        event = self.event(event_type)
        event["timestamping"]["message_digest_hex"] = _digest(event_type=event_type, payload=event["payload"])


class AuditScriptTests(SimpleTestCase):
    def setUp(self) -> None:
        self.module = _load_script_module(name="verify_audit_log", path=_STATIC_DIR / "verify-audit-log.py")
        self.signer = _Signer()
        self.published = Published(signer=self.signer)

    def _verify(
        self,
        audit: dict[str, Any] | None = None,
        *,
        online: bool = True,
        trusted: tuple[str, ...] | None = None,
        responses: Callable[[str], Any] | None = None,
    ) -> tuple[str, str, Any]:
        """Run the verifier; returns (status, printed output, fetch mock)."""
        audit = audit if audit is not None else self.published.audit
        trusted = trusted if trusted is not None else (self.signer.fingerprint,)

        def _default_fetch(url: str) -> Any:
            digest = next(
                event["timestamping"]["message_digest_hex"]
                for event in audit["audit_log"]
                if event.get("timestamping", {}).get("rekor_entry_url") == url
            )
            return _rekor_entry(digest=digest, signer=self.signer)

        out = io.StringIO()
        with (
            redirect_stdout(out),
            patch.object(self.module, "_fetch_json", side_effect=responses or _default_fetch) as fetch,
        ):
            status = self.module.verify_audit_log(
                audit_data=audit, verify_online=online, trusted_signers=trusted, allowed_hosts=(_HOST,)
            )
        return status, out.getvalue(), fetch

    def test_online_check_with_the_pinned_key_is_valid(self) -> None:
        status, _out, fetch = self._verify()
        self.assertEqual(status, "valid")
        self.assertEqual(fetch.call_count, 2)

    def test_exit_code_is_zero_only_for_valid(self) -> None:
        self.assertEqual(self.module.exit_code_for("valid"), 0)
        self.assertNotEqual(self.module.exit_code_for("untrusted_local_only"), 0)
        self.assertNotEqual(self.module.exit_code_for("invalid"), 0)
        self.assertNotEqual(self.module.exit_code_for("untrusted_local_only"), self.module.exit_code_for("invalid"))

    def test_offline_check_is_untrusted_local_only_and_never_fetches(self) -> None:
        status, _out, fetch = self._verify(online=False)
        self.assertEqual(status, "untrusted_local_only")
        fetch.assert_not_called()

    def test_without_a_pinned_key_a_matching_rekor_entry_is_not_enough(self) -> None:
        status, out, _fetch = self._verify(trusted=())
        self.assertEqual(status, "untrusted_local_only")
        self.assertIn(self.signer.fingerprint, out)

    def test_tampered_payload_is_invalid_offline(self) -> None:
        self.published.event("election_closed")["payload"]["chain_head"] = "f" * 64
        status, _out, _fetch = self._verify(online=False)
        self.assertEqual(status, "invalid")

    def test_attestation_moved_to_another_election_is_invalid(self) -> None:
        self.published.audit["election"]["id"] = ELECTION_ID + 1
        status, _out, _fetch = self._verify(online=False)
        self.assertEqual(status, "invalid")

    def test_rekor_entry_signed_by_another_key_is_invalid(self) -> None:
        stranger = _Signer()
        status, _out, _fetch = self._verify(
            responses=lambda url: _rekor_entry(digest=self.published.event("election_started")["timestamping"]["message_digest_hex"], signer=stranger)
        )
        self.assertEqual(status, "invalid")

    def test_entry_signed_by_a_trusted_key_other_than_the_committed_one_is_invalid(self) -> None:
        other_trusted = _Signer()
        status, _out, _fetch = self._verify(
            trusted=(self.signer.fingerprint, other_trusted.fingerprint),
            responses=lambda url: _rekor_entry(
                digest=next(
                    event["timestamping"]["message_digest_hex"]
                    for event in self.published.audit["audit_log"]
                    if event["timestamping"]["rekor_entry_url"] == url
                ),
                signer=other_trusted,
            ),
        )
        self.assertEqual(status, "invalid")

    def test_rekor_hash_mismatch_is_invalid(self) -> None:
        status, _out, _fetch = self._verify(responses=lambda url: _rekor_entry(digest="0" * 64, signer=self.signer))
        self.assertEqual(status, "invalid")

    def test_failed_rekor_fetch_is_invalid(self) -> None:
        def _down(url: str) -> Any:
            raise OSError("network down")

        status, out, _fetch = self._verify(responses=_down)
        self.assertEqual(status, "invalid")
        self.assertIn("network down", out)

    def test_malformed_rekor_response_is_invalid(self) -> None:
        status, _out, _fetch = self._verify(responses=lambda url: {"a": {}, "b": {}})
        self.assertEqual(status, "invalid")

    def test_export_without_attestations_is_invalid(self) -> None:
        for event in self.published.audit["audit_log"]:
            event.pop("timestamping")
        status, _out, _fetch = self._verify(online=False)
        self.assertEqual(status, "invalid")

    def test_unattested_start_or_close_is_invalid(self) -> None:
        for event_type in ("election_started", "election_closed"):
            published = Published(signer=self.signer)
            published.event(event_type).pop("timestamping")
            status, _out, _fetch = self._verify(published.audit, online=False)
            self.assertEqual(status, "invalid", event_type)

    def test_entry_url_must_be_https_on_an_allowed_host_and_is_not_fetched_otherwise(self) -> None:
        for url in (
            f"http://{_HOST}/api/v1/log/entries/uuid-1",
            "https://evil.example/api/v1/log/entries/uuid-1",
            f"https://{_HOST}.evil.example/api/v1/log/entries/uuid-1",
            f"https://user@evil.example/{_HOST}",
        ):
            published = Published(signer=self.signer)
            published.event("election_started")["timestamping"]["rekor_entry_url"] = url
            status, _out, fetch = self._verify(published.audit)
            self.assertEqual(status, "invalid", url)
            self.assertEqual(fetch.call_count, 1, url)  # only the close entry

    def test_missing_entry_url_online_is_invalid(self) -> None:
        self.published.event("election_closed")["timestamping"]["rekor_entry_url"] = ""
        status, _out, _fetch = self._verify()
        self.assertEqual(status, "invalid")

    def test_fingerprint_matches_openssl_spki_der_sha256(self) -> None:
        self.assertEqual(self.module.public_key_sha256(pem=self.signer.pem), self.signer.fingerprint)

    def test_published_script_ships_no_dev_key_as_the_production_expectation(self) -> None:
        for fingerprint in self.module.TRUSTED_SIGNER_SHA256:
            self.assertEqual(len(fingerprint), 64)
            self.assertFalse(fingerprint.startswith("99f3b7b9"), "dev key must not be pinned")


class ChainScriptTests(SimpleTestCase):
    def setUp(self) -> None:
        self.module = _load_script_module(name="verify_ballot_chain", path=_STATIC_DIR / "verify-ballot-chain.py")
        self.published = Published(checkpoint_after=0)

    def _verify(
        self,
        published: Published | None = None,
        *,
        audit: dict[str, Any] | None = None,
        export: dict[str, Any] | None = None,
        ballot: int = 0,
        **overrides: Any,
    ) -> tuple[int, str]:
        published = published or self.published
        row = published.ballots[ballot]
        params: dict[str, Any] = {
            "election_id": ELECTION_ID,
            "ballot_receipt_code": row["ballot_hash"],
            "previous_ledger_hash": row["previous_chain_hash"],
            "current_ledger_hash": published.head,
            "my_ranking": ",".join(row["ranking"]),
            "my_weight": row["weight"],
        }
        out = io.StringIO()
        with redirect_stdout(out):
            code = self.module.verify_chain(
                export=export if export is not None else published.export,
                audit_data=audit if audit is not None else published.audit,
                **{**params, **overrides},
            )
        return code, out.getvalue()

    def test_reconstructs_the_chain_from_an_unordered_export(self) -> None:
        shuffled = list(self.published.ballots)
        random.shuffle(shuffled)
        ordered = self.module.reconstruct_chain_order(ballots=shuffled, genesis_hash=self.published.genesis)
        self.assertEqual([row["ballot_hash"] for row in ordered], [row["ballot_hash"] for row in self.published.ballots])

    def test_untampered_pair_and_receipt_verify(self) -> None:
        code, out = self._verify()
        self.assertEqual(code, 0, out)

    def test_every_voter_in_the_chain_can_verify_their_own_row(self) -> None:
        for ballot in range(3):
            self.assertEqual(self._verify(ballot=ballot)[0], 0)

    def test_legacy_election_keeps_verifying_under_the_old_genesis_rule(self) -> None:
        legacy = Published(version=1)
        code, out = self._verify(legacy)
        self.assertEqual(code, 0, out)

    def test_previous_ledger_hash_mismatch_fails(self) -> None:
        code, out = self._verify(previous_ledger_hash="e" * 64)
        self.assertEqual(code, 1)
        self.assertNotIn("Chain integrity verified", out)

    def test_own_row_with_a_different_ranking_fails(self) -> None:
        self.assertEqual(self._verify(my_ranking="alice,bob")[0], 1)

    def test_own_row_with_a_different_weight_fails(self) -> None:
        self.assertEqual(self._verify(my_weight=99)[0], 1)

    def test_own_row_not_counted_fails(self) -> None:
        self.published.ballots[0]["is_counted"] = False
        self.assertEqual(self._verify()[0], 1)

    def test_own_row_superseded_fails(self) -> None:
        self.published.ballots[0]["superseded_by"] = self.published.ballots[1]["ballot_hash"]
        self.assertEqual(self._verify()[0], 1)

    def test_receipt_not_in_the_export_exits_3(self) -> None:
        self.assertEqual(self._verify(ballot_receipt_code="0" * 64)[0], 3)

    def test_unset_ranking_is_incomplete_not_a_pass(self) -> None:
        code, _out = self._verify(my_ranking="")
        self.assertEqual(code, 4)

    def test_recomputed_chain_with_a_different_head_than_the_attested_close_fails(self) -> None:
        # A rewrite that recomputes every later chain hash is self-consistent; only the attested head exposes it.
        rewritten = Published(checkpoint_after=0)
        rewritten.ballots[1]["ranking"] = ["bob"]
        forged_ballot_hash = "ab" * 32
        rewritten.ballots[1]["ballot_hash"] = forged_ballot_hash
        previous = rewritten.ballots[0]["chain_hash"]
        for row in rewritten.ballots[1:]:
            row["previous_chain_hash"] = previous
            row["chain_hash"] = election_chain_next_hash(previous_chain_hash=previous, ballot_hash=row["ballot_hash"])
            previous = row["chain_hash"]
        rewritten.export["chain_head"] = previous
        code, out = self._verify(rewritten, audit=self.published.audit, export=rewritten.export, ballot=0)
        self.assertEqual(code, 1, out)

    def test_audit_file_of_another_election_fails(self) -> None:
        other = copy.deepcopy(self.published.audit)
        other["election"]["id"] = ELECTION_ID + 1
        other["election_id"] = ELECTION_ID + 1
        self.assertEqual(self._verify(audit=other)[0], 1)

    def test_stale_audit_file_from_the_same_election_fails(self) -> None:
        stale = copy.deepcopy(self.published.audit)
        stale["chain_head"] = "d" * 64
        self.assertEqual(self._verify(audit=stale)[0], 1)
        no_close = copy.deepcopy(self.published.audit)
        no_close["audit_log"] = [e for e in no_close["audit_log"] if e["event_type"] != "election_closed"]
        self.assertEqual(self._verify(audit=no_close)[0], 1)

    def test_export_of_another_election_fails(self) -> None:
        export = copy.deepcopy(self.published.export)
        export["election_id"] = ELECTION_ID + 1
        self.assertEqual(self._verify(export=export)[0], 1)

    def test_manifest_that_does_not_match_the_attested_digest_fails(self) -> None:
        self.published.event("election_started")["payload"]["config_manifest"]["number_of_seats"] = 9
        self.published.restamp("election_started")
        self.assertEqual(self._verify()[0], 1)

    def test_export_manifest_that_differs_from_the_attested_one_fails(self) -> None:
        self.published.audit["election"]["config_manifest"]["quorum"] = 0
        self.assertEqual(self._verify()[0], 1)

    def test_genesis_not_derived_from_the_manifest_fails(self) -> None:
        self.published.export["genesis_hash"] = election_genesis_chain_hash(ELECTION_ID)
        self.assertEqual(self._verify()[0], 1)

    def test_downgrading_a_v2_election_to_the_legacy_genesis_fails(self) -> None:
        legacy_genesis = election_genesis_chain_hash(ELECTION_ID)
        downgraded = Published(version=1)
        started = self.published.event("election_started")["payload"]
        downgraded.event("election_started")["payload"] = started
        downgraded.restamp("election_started")
        self.assertEqual(downgraded.genesis, legacy_genesis)
        code, _out = self._verify(downgraded)
        self.assertEqual(code, 1)

    def test_ranking_naming_a_candidate_outside_the_manifest_fails(self) -> None:
        self.published.ballots[2]["ranking"] = ["mallory"]
        self.assertEqual(self._verify(ballot=0)[0], 1)

    def test_checkpoint_head_that_is_not_in_the_chain_fails(self) -> None:
        self.published.event("chain_head_checkpoint")["payload"]["chain_head"] = "c" * 64
        self.published.restamp("chain_head_checkpoint")
        self.assertEqual(self._verify()[0], 1)

    def test_checkpoints_must_not_go_backwards(self) -> None:
        later = _attested(
            event_type="chain_head_checkpoint", payload={"chain_head": self.published.ballots[2]["chain_hash"]}
        )
        earlier = _attested(
            event_type="chain_head_checkpoint", payload={"chain_head": self.published.ballots[0]["chain_hash"]}
        )
        log = self.published.audit["audit_log"]
        log[1:2] = [later, earlier]
        self.assertEqual(self._verify()[0], 1)

    def test_without_an_audit_file_the_chain_is_not_anchored(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            code = self.module.verify_chain(
                export=self.published.export,
                audit_data=None,
                election_id=ELECTION_ID,
                ballot_receipt_code=self.published.ballots[0]["ballot_hash"],
                previous_ledger_hash="",
                current_ledger_hash="",
                my_ranking="bob,alice",
                my_weight=1,
            )
        self.assertEqual(code, 4)
        self.assertNotIn("Chain integrity verified", out.getvalue())

    def test_broken_chain_links_fail(self) -> None:
        self.published.ballots[1]["chain_hash"] = "9" * 64
        self.assertEqual(self._verify()[0], 1)


class HashScriptTests(SimpleTestCase):
    def setUp(self) -> None:
        self.module = _load_script_module(name="verify_ballot_hash", path=_STATIC_DIR / "verify-ballot-hash.py")

    def test_matches_ballot_compute_hash(self) -> None:
        kwargs: dict[str, Any] = {
            "election_id": 123,
            "credential_public_id": "cred-public-1",
            "ranking": [10, 12, 99],
            "weight": 2,
            "nonce": "n" * 32,
        }
        self.assertEqual(self.module.compute_ballot_hash(**kwargs), Ballot.compute_hash(**kwargs))

    def test_unknown_username_is_a_clear_error_not_a_traceback(self) -> None:
        with self.assertRaises(SystemExit) as raised:
            self.module.ranking_ids(ranking="alice,mallory", candidate_ids_by_username={"alice": 1})
        self.assertIn("mallory", str(raised.exception))
