import base64
import copy
import hashlib
import importlib.util
import io
import json
import random
import re
import shutil
import subprocess
import tempfile
import urllib.request
import urllib.response
from collections.abc import Callable
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from email.message import Message
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import skipUnless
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


def run_as_script(filename: str, **inputs: object) -> tuple[int | str | None, str]:
    """Run a published script as a voter does: values typed into its input block, then ``python <script>``.

    Returns the exit code (or the message it exited with) and what it printed. The values replace the
    block's closing comment, so the script's own lines keep their numbers.
    """
    path = _STATIC_DIR / filename
    end_of_input = "# ===== END OF USER INPUT ====="
    source = path.read_text(encoding="utf-8")
    if end_of_input not in source:
        raise AssertionError(f"{filename} has no user input block")
    typed = "; ".join(f"{name} = {value!r}" for name, value in inputs.items())
    out = io.StringIO()
    with redirect_stdout(out):
        try:
            exec(compile(source.replace(end_of_input, typed, 1), str(path), "exec"), {"__name__": "__main__"})
        except SystemExit as exc:
            return exc.code, out.getvalue()
    raise AssertionError(f"{filename} ran without exiting")


_CHAINED_EVENT_TYPES = frozenset(
    {"election_started", "election_end_extended", "chain_head_checkpoint", "election_closed", "tally_completed"}
)
# The events whose signing time the verifier compares with their own transitioned_at.
_TIME_BOUND_EVENT_TYPES = frozenset({"election_started", "election_closed", "tally_completed"})


def _canonical(
    *, event_type: str, payload: dict[str, Any], election_id: int = ELECTION_ID, previous: str | None = None
) -> bytes:
    """The message the server signs (core.elections_timestamping.get_canonical_bytes), spelled out."""
    message = {"election_id": election_id, "event_type": event_type, "payload": payload, "previous_digest": previous}
    return json.dumps(message, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _digest(
    *, event_type: str, payload: dict[str, Any], election_id: int = ELECTION_ID, previous: str | None = None
) -> str:
    return hashlib.sha256(
        _canonical(event_type=event_type, payload=payload, election_id=election_id, previous=previous)
    ).hexdigest()


def _relink(audit_log: list[dict[str, Any]], *, from_event_type: str | None = None) -> None:
    """Recompute the digests of the chained events, as an attacker who edited one and re-signed everything after it.

    Events before the first ``from_event_type`` keep their digests.
    """
    previous: str | None = None
    relinking = from_event_type is None
    for event in audit_log:
        if event["event_type"] not in _CHAINED_EVENT_TYPES:
            continue
        relinking = relinking or event["event_type"] == from_event_type
        stamp = event.get("timestamping")
        digest = _digest(event_type=event["event_type"], payload=event["payload"], previous=previous)
        if stamp is not None:
            if relinking:
                stamp["message_digest_hex"] = digest
            digest = stamp["message_digest_hex"]
        previous = digest


class _Signer:
    """A throwaway Rekor signing key with the two forms the verifiers see: PEM and DER fingerprint."""

    def __init__(self) -> None:
        public_key = ec.generate_private_key(ec.SECP256R1()).public_key()
        self.pem = public_key.public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        ).decode("ascii")
        der = public_key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        self.fingerprint = hashlib.sha256(der).hexdigest()


_FIRST_INTEGRATED_TIME = 1_767_323_047


def _rekor_entry(
    *, digest: str, signer: _Signer, uuid: str = "uuid-1", index: int = 0, integrated_time: int = _FIRST_INTEGRATED_TIME
) -> dict[str, Any]:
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
    return {
        uuid: {
            "logIndex": index,
            "integratedTime": integrated_time,
            "body": base64.b64encode(json.dumps(body).encode()).decode(),
        }
    }


_attested_count = 0


def _attested(*, event_type: str, payload: dict[str, Any], attested: bool = True) -> dict[str, Any]:
    """An event as exported; each attested one is logged a minute after the previous one built.

    Time-bound events get a ``transitioned_at`` half a minute before their logging time, unless given one.
    The digest here is that of a first chained event; ``_relink`` makes a list of events consistent.
    """
    global _attested_count
    integrated = datetime.fromtimestamp(_FIRST_INTEGRATED_TIME + 60 * (_attested_count + 1), tz=UTC)
    if event_type in _TIME_BOUND_EVENT_TYPES and "transitioned_at" not in payload:
        payload = {"transitioned_at": (integrated - timedelta(seconds=30)).isoformat(), **payload}
    event: dict[str, Any] = {"timestamp": "2026-12-19", "event_type": event_type, "payload": payload}
    if attested:
        _attested_count += 1
        log_id = f"uuid-{event_type}-{_attested_count}"
        event["timestamping"] = {
            "version": 1,
            "rekor_log_id": log_id,
            "rekor_log_index": 1000 + _attested_count,
            "rekor_integrated_time": integrated.isoformat().replace("+00:00", "Z"),
            "rekor_entry_url": f"https://{_HOST}/api/v1/log/entries/{log_id}",
            "message_digest_hex": _digest(event_type=event_type, payload=payload),
            "canonical_message_version": 2,
        }
    return event


def _rekor_response_for(event: dict[str, Any], signer: _Signer) -> dict[str, Any]:
    """What Rekor returns for an exported event's entry."""
    stamp = event["timestamping"]
    return _rekor_entry(
        digest=stamp["message_digest_hex"],
        signer=signer,
        uuid=stamp["rekor_log_id"],
        index=stamp["rekor_log_index"],
        integrated_time=int(datetime.fromisoformat(stamp["rekor_integrated_time"]).timestamp()),
    )


def _manifest(*, election_id: int = ELECTION_ID, usernames: tuple[str, ...] = ("alice", "bob")) -> dict[str, Any]:
    return {
        "version": 1,
        "election_id": election_id,
        "number_of_seats": 1,
        "quorum": 10,
        "credential_count": 3,
        "eligible_weight_total": 6,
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

    def __init__(
        self,
        *,
        version: int = 2,
        signer: _Signer | None = None,
        checkpoint_after: int | None = None,
        manifest: dict[str, Any] | None = None,
    ) -> None:
        self.signer = signer
        self.manifest = {**_manifest(), **(manifest or {})}
        if version == 2:
            digest = _manifest_sha256(self.manifest)
            self.genesis = election_chain_anchor_hash(election_id=ELECTION_ID, config_manifest_sha256=digest)
        else:
            self.genesis = election_genesis_chain_hash(ELECTION_ID)

        self.version = version
        self.ballots: list[dict[str, Any]] = []
        previous = self.genesis
        for index, (ranking, ranking_ids) in enumerate(((["bob", "alice"], [2, 1]), (["alice"], [1]), (["bob"], [2])), start=1):
            ballot_hash = Ballot.compute_hash(
                election_id=ELECTION_ID, credential_public_id=f"cred-{index}", ranking=ranking_ids, weight=index, nonce="0" * 32
            )
            chain_hash = self.next_chain_hash(
                previous=previous, ballot_hash=ballot_hash, ranking_ids=ranking_ids, weight=index, supersedes=""
            )
            row: dict[str, Any] = {
                "ranking": ranking,
                "ranking_candidate_ids": ranking_ids,
                "weight": index,
                "ballot_hash": ballot_hash,
                "is_counted": True,
                "chain_hash": chain_hash,
                "previous_chain_hash": previous,
                "superseded_by": None,
            }
            if version == 2:
                row["supersedes"] = ""
            self.ballots.append(row)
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
        _relink(events)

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

    def next_chain_hash(
        self, *, previous: str, ballot_hash: str, ranking_ids: list[int], weight: int, supersedes: str
    ) -> str:
        """The chain rule of this version, spelled out independently of the production helper."""
        if self.version == 1:
            return election_chain_next_hash(previous_chain_hash=previous, ballot_hash=ballot_hash)
        content = hashlib.sha256(
            json.dumps(
                {"ranking": ranking_ids, "supersedes": supersedes, "weight": weight},
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        return hashlib.sha256(f"{previous}:{ballot_hash}:{content}".encode()).hexdigest()

    def rechain(self, *, from_index: int = 0) -> None:
        """Recompute every chain hash from a row on, as an attacker who rewrote a row would."""
        previous = self.genesis if from_index == 0 else self.ballots[from_index - 1]["chain_hash"]
        for row in self.ballots[from_index:]:
            row["previous_chain_hash"] = previous
            row["chain_hash"] = self.next_chain_hash(
                previous=previous,
                ballot_hash=row["ballot_hash"],
                ranking_ids=row["ranking_candidate_ids"],
                weight=row["weight"],
                supersedes=row.get("supersedes", ""),
            )
            previous = row["chain_hash"]
        self.head = previous
        self.export["chain_head"] = previous

    def revote(self, *, replaced: int, by: int) -> None:
        """Ballot ``by`` replaces ballot ``replaced`` (an earlier one), the way submit_ballot records it."""
        old, new = self.ballots[replaced], self.ballots[by]
        new["supersedes"] = old["ballot_hash"]
        old["superseded_by"] = new["ballot_hash"]
        old["is_counted"] = False
        self.rechain()

    def event(self, event_type: str) -> dict[str, Any]:
        return next(event for event in self.audit["audit_log"] if event["event_type"] == event_type)

    def restamp(self, event_type: str) -> None:
        """Make an edited event's digest, and those of the events after it, match again, as an attacker would."""
        _relink(self.audit["audit_log"], from_event_type=event_type)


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
            event = next(
                event for event in audit["audit_log"] if event.get("timestamping", {}).get("rekor_entry_url") == url
            )
            return _rekor_response_for(event, self.signer)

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

    def test_a_start_that_commits_to_a_key_that_is_not_pinned_is_invalid_offline(self) -> None:
        # Offline no Rekor entry is read, so only the committed key tells a stranger's export apart.
        status, out, _fetch = self._verify(online=False, trusted=(_Signer().fingerprint,))

        self.assertEqual(status, "invalid", out)
        self.assertIn("the signer key in election_started is not one of the pinned keys", out)
        self.assertIn("INVALID: 1 check(s) failed", out)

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
        status, out, _fetch = self._verify(
            responses=lambda url: _rekor_response_for(
                next(e for e in self.published.audit["audit_log"] if e["timestamping"]["rekor_entry_url"] == url),
                stranger,
            )
        )
        self.assertEqual(status, "invalid")
        self.assertIn("signed by a key that is not pinned", out)

    def test_entry_signed_by_a_trusted_key_other_than_the_committed_one_is_invalid(self) -> None:
        other_trusted = _Signer()
        status, _out, _fetch = self._verify(
            trusted=(self.signer.fingerprint, other_trusted.fingerprint),
            responses=lambda url: _rekor_response_for(
                next(
                    event
                    for event in self.published.audit["audit_log"]
                    if event["timestamping"]["rekor_entry_url"] == url
                ),
                other_trusted,
            ),
        )
        self.assertEqual(status, "invalid")

    def test_rekor_hash_mismatch_is_invalid(self) -> None:
        # The entry is the exported one in every other respect, so only the logged hash is wrong.
        logged = copy.deepcopy(self.published.audit["audit_log"])
        for event in logged:
            event["timestamping"]["message_digest_hex"] = "0" * 64
        status, out, _fetch = self._verify(
            responses=lambda url: _rekor_response_for(
                next(e for e in logged if e["timestamping"]["rekor_entry_url"] == url), self.signer
            )
        )
        self.assertEqual(status, "invalid")
        self.assertIn("logged hash", out)

    def test_failed_rekor_fetch_is_invalid(self) -> None:
        def _down(url: str) -> Any:
            raise OSError("network down")

        status, out, _fetch = self._verify(responses=_down)
        self.assertEqual(status, "invalid")
        self.assertIn("network down", out)

    def test_malformed_rekor_response_is_invalid(self) -> None:
        status, _out, _fetch = self._verify(responses=lambda url: {"a": {}, "b": {}})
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

    def test_entry_url_with_a_port_or_dot_segments_or_backslash_is_never_fetched(self) -> None:
        for url in (
            f"https://{_HOST}:9999/api/v1/log/entries/uuid-1",
            f"https://{_HOST}/api/v1/log/entries/../../../x",
            f"https://{_HOST}/api/v1/log/entries/%2e%2e/x",
            f"https://{_HOST}/api/v1/log/entries/uuid-1?a=b",
            f"https://{_HOST}\\@evil.example/api/v1/log/entries/uuid-1",
            f"https://{_HOST}:http/api/v1/log/entries/uuid-1",
        ):
            published = Published(signer=self.signer)
            published.event("election_started")["timestamping"]["rekor_entry_url"] = url
            status, _out, fetch = self._verify(published.audit)
            self.assertEqual(status, "invalid", url)
            self.assertEqual(fetch.call_count, 1, url)

    def test_entries_must_be_logged_in_event_order(self) -> None:
        start, close = self.published.event("election_started"), self.published.event("election_closed")
        start["timestamping"]["rekor_integrated_time"], close["timestamping"]["rekor_integrated_time"] = (
            close["timestamping"]["rekor_integrated_time"],
            start["timestamping"]["rekor_integrated_time"],
        )

        status, out, _fetch = self._verify()

        self.assertEqual(status, "invalid")
        self.assertIn("order", out)

    def test_exported_log_id_index_and_time_must_be_what_rekor_returns(self) -> None:
        for field, wrong, problem in (
            ("rekor_log_id", "uuid-someone-else", "the export says"),
            ("rekor_log_index", 7, "log index"),
            ("rekor_integrated_time", "2026-01-01T00:00:00Z", "differs from the exported one"),
        ):
            published = Published(signer=self.signer)
            event = published.event("election_closed")
            honest = _rekor_response_for(event, self.signer)
            event["timestamping"][field] = wrong
            status, out, _fetch = self._verify(published.audit, responses=lambda url, honest=honest: honest)
            self.assertEqual(status, "invalid", field)
            self.assertIn(problem, out)

    def test_the_refusal_of_version_1_messages_follows_the_attested_start_not_the_unattested_header(self) -> None:
        # Version 1 digests carry no election id, so the entry could be replayed into another election.
        event = self.published.event("election_closed")
        event["timestamping"]["canonical_message_version"] = 1
        event["timestamping"]["message_digest_hex"] = hashlib.sha256(
            json.dumps(
                {"event_type": "election_closed", "payload": event["payload"]}, sort_keys=True, separators=(",", ":")
            ).encode()
        ).hexdigest()
        self.published.audit["chain_version"] = 1

        status, out, _fetch = self._verify(online=False)

        self.assertEqual(status, "invalid")
        self.assertIn("version 1", out)

    def test_version_1_messages_carry_no_chain_and_no_timing_check(self) -> None:
        legacy = Published(version=1, signer=self.signer)
        for event in legacy.audit["audit_log"]:
            event["payload"].pop("transitioned_at", None)
            event["timestamping"]["canonical_message_version"] = 1
            event["timestamping"]["message_digest_hex"] = hashlib.sha256(
                json.dumps(
                    {"event_type": event["event_type"], "payload": event["payload"]}, sort_keys=True, separators=(",", ":")
                ).encode()
            ).hexdigest()

        status, out, _fetch = self._verify(legacy.audit)

        self.assertEqual(status, "valid", out)

    # The attestations of one election form a chain: each message holds the digest of the one before it.

    def _checkpointed(self) -> Published:
        return Published(signer=self.signer, checkpoint_after=0)

    def test_a_complete_attestation_chain_is_valid(self) -> None:
        published = self._checkpointed()
        status, out, _fetch = self._verify(published.audit)
        self.assertEqual(status, "valid", out)

    def test_an_attestation_removed_from_the_chain_is_invalid(self) -> None:
        published = self._checkpointed()
        published.audit["audit_log"].remove(published.event("chain_head_checkpoint"))

        status, out, _fetch = self._verify(published.audit, online=False)

        self.assertEqual(status, "invalid")
        self.assertIn("chain", out)

    def test_an_attestation_inserted_into_the_chain_is_invalid(self) -> None:
        published = self._checkpointed()
        # A correctly signed checkpoint of its own, which the close entry never committed to.
        extra = _attested(event_type="chain_head_checkpoint", payload={"chain_head": published.head})
        published.audit["audit_log"].insert(2, extra)
        extra["timestamping"]["message_digest_hex"] = _digest(
            event_type="chain_head_checkpoint",
            payload=extra["payload"],
            previous=published.event("chain_head_checkpoint")["timestamping"]["message_digest_hex"],
        )

        status, out, _fetch = self._verify(published.audit, online=False)

        self.assertEqual(status, "invalid")
        self.assertIn("chain", out)

    def test_reordered_attestations_are_invalid(self) -> None:
        published = self._checkpointed()
        log = published.audit["audit_log"]
        log[0], log[1] = log[1], log[0]

        status, out, _fetch = self._verify(published.audit, online=False)

        self.assertEqual(status, "invalid")
        self.assertIn("chain", out)

    def test_a_rewritten_close_leaves_the_attested_tally_pointing_at_the_original(self) -> None:
        published = self._checkpointed()
        published.audit["audit_log"].append(_attested(event_type="tally_completed", payload={"elected": [1]}))
        published.restamp("tally_completed")
        published.event("election_closed")["payload"]["chain_head"] = "f" * 64
        close = published.event("election_closed")
        # The forger gets the new close signed (a fresh digest) but cannot change what the tally committed to.
        close["timestamping"]["message_digest_hex"] = _digest(
            event_type="election_closed",
            payload=close["payload"],
            previous=published.event("chain_head_checkpoint")["timestamping"]["message_digest_hex"],
        )

        status, out, _fetch = self._verify(published.audit, online=False)

        self.assertEqual(status, "invalid")
        self.assertIn("tally_completed", out)

    def test_an_unattested_entry_still_belongs_to_the_chain(self) -> None:
        # The sweep gave up on the checkpoint (or refused it as stale); the later entries committed to it.
        published = self._checkpointed()
        published.event("chain_head_checkpoint").pop("timestamping")
        _relink(published.audit["audit_log"])
        status, out, _fetch = self._verify(published.audit, online=False)
        self.assertEqual(status, "invalid")
        self.assertIn("chain_head_checkpoint carries no attestation", out)
        self.assertNotIn("chain", out.replace("chain_head", ""))

    # The close and tally must be signed soon after they happened, which a re-signed forgery is not.

    def _signed_after(self, event_type: str, delay: timedelta) -> tuple[str, str]:
        published = Published(signer=self.signer)
        event = published.event(event_type)
        transitioned = datetime.fromisoformat(event["payload"]["transitioned_at"])
        event["timestamping"]["rekor_integrated_time"] = (
            (transitioned + delay).isoformat().replace("+00:00", "Z")
        )
        status, out, _fetch = self._verify(published.audit)
        return status, out

    def test_a_close_signed_within_the_tolerance_is_valid(self) -> None:
        status, out = self._signed_after("election_closed", timedelta(hours=6))
        self.assertEqual(status, "valid", out)

    def test_a_close_signed_days_after_it_happened_is_invalid(self) -> None:
        status, out = self._signed_after("election_closed", timedelta(days=2))
        self.assertEqual(status, "invalid")
        self.assertIn("transitioned_at", out)

    def test_a_close_signed_before_it_happened_is_invalid(self) -> None:
        status, out = self._signed_after("election_closed", timedelta(hours=-3))
        self.assertEqual(status, "invalid")
        self.assertIn("transitioned_at", out)

    def test_a_tally_signed_days_late_is_invalid(self) -> None:
        published = Published(signer=self.signer)
        tally = _attested(event_type="tally_completed", payload={"elected": [1]})
        published.audit["audit_log"].append(tally)
        published.restamp("tally_completed")
        transitioned = datetime.fromisoformat(tally["payload"]["transitioned_at"])
        tally["timestamping"]["rekor_integrated_time"] = (transitioned + timedelta(days=3)).isoformat().replace(
            "+00:00", "Z"
        )

        status, _out, _fetch = self._verify(published.audit)

        self.assertEqual(status, "invalid")

    def test_a_close_without_transitioned_at_cannot_be_timed_and_is_invalid(self) -> None:
        published = Published(signer=self.signer)
        published.event("election_closed")["payload"].pop("transitioned_at")
        published.restamp("election_closed")

        status, out, _fetch = self._verify(published.audit, online=False)

        self.assertEqual(status, "invalid")
        self.assertIn("transitioned_at", out)

    def test_unattested_checkpoint_or_tally_in_a_finished_election_is_invalid(self) -> None:
        for event_type, payload in (
            ("chain_head_checkpoint", {"chain_head": "a" * 64}),
            ("tally_completed", {"elected": [1]}),
        ):
            published = Published(signer=self.signer)
            published.audit["audit_log"].append(_attested(event_type=event_type, payload=payload, attested=False))
            status, out, _fetch = self._verify(published.audit, online=False)
            self.assertEqual(status, "invalid", event_type)
            self.assertIn(event_type, out)

    def test_missing_entry_url_online_is_invalid(self) -> None:
        self.published.event("election_closed")["timestamping"]["rekor_entry_url"] = ""
        status, _out, _fetch = self._verify()
        self.assertEqual(status, "invalid")

    def _assert_only_failure(self, status: str, out: str, reason: str) -> None:
        self.assertEqual(status, "invalid", out)
        self.assertIn(reason, out)
        self.assertIn("INVALID: 1 check(s) failed", out)

    def test_a_start_signed_days_after_it_happened_is_invalid(self) -> None:
        # The time moves in the payload: a later logging time would also put the start after the close.
        start = self.published.event("election_started")
        signed = datetime.fromisoformat(start["timestamping"]["rekor_integrated_time"])
        start["payload"]["transitioned_at"] = (signed - timedelta(days=2)).isoformat()
        self.published.restamp("election_started")

        status, out, _fetch = self._verify()

        self._assert_only_failure(status, out, "election_started: signed 2 days, 0:00:00 after its transitioned_at")

    def test_a_log_without_the_close_is_invalid(self) -> None:
        published = Published(signer=self.signer)
        published.audit["audit_log"].remove(published.event("election_closed"))

        status, out, _fetch = self._verify(published.audit)

        self._assert_only_failure(status, out, "no attested election_closed event")

    def test_a_rekor_entry_of_another_kind_is_invalid(self) -> None:
        def _other_kind(url: str) -> Any:
            event = next(e for e in self.published.audit["audit_log"] if e["timestamping"]["rekor_entry_url"] == url)
            ((log_id, entry),) = _rekor_response_for(event, self.signer).items()
            body = json.loads(base64.b64decode(entry["body"])) | {"kind": "rekord"}
            return {log_id: entry | {"body": base64.b64encode(json.dumps(body).encode()).decode()}}

        status, out, _fetch = self._verify(responses=_other_kind)

        self.assertEqual(status, "invalid")
        self.assertIn("unexpected Rekor entry kind 'rekord'", out)

    def test_a_checkpoint_without_a_chain_head_is_invalid(self) -> None:
        published = self._checkpointed()
        published.event("chain_head_checkpoint")["payload"]["chain_head"] = "not a hash"
        published.restamp("chain_head_checkpoint")

        status, out, _fetch = self._verify(published.audit)

        self._assert_only_failure(status, out, "chain_head_checkpoint has no valid chain_head")

    def test_malformed_exports_are_invalid_and_say_why(self) -> None:
        def unreadable_key(audit: dict[str, Any]) -> None:
            audit["audit_log"][0]["payload"]["rekor_signer_public_key"] = "not a key"
            _relink(audit["audit_log"])

        def start_without_fields(audit: dict[str, Any]) -> None:
            audit["audit_log"][0]["payload"] = "started"
            _relink(audit["audit_log"])

        for reason, damage in (
            ("the attested payload has no usable transitioned_at", start_without_fields),
            ("no audit_log list", lambda audit: audit.update(audit_log={})),
            ("audit_log holds a non-object event", lambda audit: audit["audit_log"].append("an event")),
            ("unreadable signer key (not a PEM public key)", unreadable_key),
            (
                "unknown canonical_message_version 3",
                lambda audit: audit["audit_log"][1]["timestamping"].update(canonical_message_version=3),
            ),
            (
                "election_closed: the export has no usable rekor_integrated_time",
                lambda audit: audit["audit_log"][1]["timestamping"].update(rekor_integrated_time=None),
            ),
        ):
            with self.subTest(reason):
                published = Published(signer=self.signer)
                damage(published.audit)

                status, out, _fetch = self._verify(published.audit)

                self.assertEqual(status, "invalid", out)
                self.assertIn(reason, out)

    def test_an_offline_check_does_not_need_the_logging_time(self) -> None:
        self.published.event("election_closed")["timestamping"]["rekor_integrated_time"] = None

        status, out, _fetch = self._verify(online=False)

        self.assertEqual(status, "untrusted_local_only", out)

    def test_version_2_digests_cannot_be_checked_without_the_election_id(self) -> None:
        # Version 1 messages carry no id, so nothing else misses it.
        legacy = Published(version=1, signer=self.signer)
        for event in legacy.audit["audit_log"]:
            event["timestamping"]["canonical_message_version"] = 1
            event["timestamping"]["message_digest_hex"] = hashlib.sha256(
                json.dumps(
                    {"event_type": event["event_type"], "payload": event["payload"]}, sort_keys=True, separators=(",", ":")
                ).encode()
            ).hexdigest()
        legacy.audit["election"] = {}

        status, out, _fetch = self._verify(legacy.audit)

        self._assert_only_failure(status, out, "no election id")

    def test_events_nobody_signs_stay_out_of_the_attestation_chain(self) -> None:
        # A real export holds one such row for every tally round, between the signed entries.
        self.published.audit["audit_log"].insert(1, {"event_type": "tally_round", "payload": {"round": 1}})

        status, out, _fetch = self._verify()

        self.assertEqual(status, "valid", out)

    def test_an_election_whose_start_commits_no_signer_key_is_held_to_the_pinned_key(self) -> None:
        published = Published()

        self.assertEqual(self._verify(published.audit)[0], "valid")
        self.assertEqual(self._verify(published.audit, trusted=(_Signer().fingerprint,))[0], "invalid")

    def test_the_rekor_fetch_follows_no_redirect(self) -> None:
        requested: list[str] = []
        redirect = False

        def _https_open(_handler: object, request: urllib.request.Request) -> urllib.response.addinfourl:
            requested.append(request.full_url)
            headers = Message()
            if redirect:
                headers["Location"] = "https://evil.example/entry"
                body, status = b"", 302
            else:
                event = next(
                    e for e in self.published.audit["audit_log"] if e["timestamping"]["rekor_entry_url"] == request.full_url
                )
                body, status = json.dumps(_rekor_response_for(event, self.signer)).encode(), 200
            response = urllib.response.addinfourl(io.BytesIO(body), headers, request.full_url, status)
            response.msg = "answer"
            return response

        def _run() -> tuple[str, str]:
            out = io.StringIO()
            with redirect_stdout(out), patch.object(urllib.request.HTTPSHandler, "https_open", _https_open):
                status = self.module.verify_audit_log(
                    audit_data=self.published.audit,
                    verify_online=True,
                    trusted_signers=(self.signer.fingerprint,),
                    allowed_hosts=(_HOST,),
                )
            return status, out.getvalue()

        status, out = _run()
        self.assertEqual(status, "valid", out)

        requested.clear()
        redirect = True
        status, out = _run()

        self.assertEqual(status, "invalid", out)
        self.assertIn("HTTP Error 302", out)
        self.assertEqual({url.split("/")[2] for url in requested}, {_HOST})

    def test_the_script_reads_the_download_next_to_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            audit = Path(tmp, "public-audit.json")
            inputs: dict[str, object] = {"audit_file": str(audit), "verify_rekor_online": False}

            # No signer key committed: the script's own pinned key is not the one these entries use.
            audit.write_text(json.dumps(Published().audit))
            code, out = run_as_script("verify-audit-log.py", **inputs)
            self.assertEqual(code, 4, out)

            audit.write_text("[]")
            code, _out = run_as_script("verify-audit-log.py", **inputs)
            self.assertEqual(code, "public-audit.json must contain a JSON object")

    @skipUnless(shutil.which("openssl"), "openssl is not installed")
    def test_fingerprint_matches_what_openssl_computes_for_a_generated_key(self) -> None:
        # The maintainers pinned `openssl pkey -in key.pem -pubout -outform DER | sha256sum`.
        private_key = ec.generate_private_key(ec.SECP256R1())
        private_pem = private_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        public_pem = private_key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        der = subprocess.run(
            ["openssl", "pkey", "-pubout", "-outform", "DER"], input=private_pem, capture_output=True, check=True
        ).stdout

        self.assertEqual(self.module.public_key_sha256(pem=public_pem.decode("ascii")), hashlib.sha256(der).hexdigest())

    def test_published_script_ships_no_dev_key_as_the_production_expectation(self) -> None:
        self.assertTrue(self.module.TRUSTED_SIGNER_SHA256, "the production signer key must be pinned")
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
        row = published.ballots[ballot] if published.ballots else {}
        params: dict[str, Any] = {
            "election_id": ELECTION_ID,
            "ballot_receipt_code": row.get("ballot_hash", ""),
            "previous_ledger_hash": row.get("previous_chain_hash", ""),
            "final_chain_head": published.head,
            "my_current_ledger_hash": row.get("chain_hash", ""),
            "my_ranking": ",".join(row.get("ranking", [])),
            "my_weight": row.get("weight"),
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
        ordered = self.module.reconstruct_chain_order(
            ballots=shuffled, genesis_hash=self.published.genesis, chain_version=2
        )
        self.assertEqual([row["ballot_hash"] for row in ordered], [row["ballot_hash"] for row in self.published.ballots])

    def test_the_current_ledger_hash_of_a_receipt_is_checked_against_the_voters_own_row(self) -> None:
        # The receipt's "current ledger hash" is the voter's own chain hash, not the election's final head.
        self.assertNotEqual(self.published.ballots[0]["chain_hash"], self.published.head)
        code, out = self._verify(ballot=0)
        self.assertEqual(code, 0, out)

        code, out = self._verify(my_current_ledger_hash="f" * 64)
        self.assertEqual(code, 1)
        self.assertIn("current ledger hash", out)

    def test_a_wrong_final_chain_head_fails_and_an_empty_receipt_hash_is_reported_as_not_checked(self) -> None:
        code, out = self._verify(final_chain_head="e" * 64)
        self.assertEqual(code, 1)
        self.assertIn("final chain head", out)

        code, out = self._verify(my_current_ledger_hash="")
        self.assertEqual(code, 4)
        self.assertIn("Not checked", out)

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

    def test_own_row_superseded_fails(self) -> None:
        # An honest publication after a re-vote: only the check of the voter's own row rejects the old receipt.
        self.published.revote(replaced=0, by=2)
        self._republished(self.published)

        code, out = self._verify(ballot=0)

        self.assertEqual(code, 1, out)
        self.assertIn("not the one counted for you", out)

    def test_receipt_not_in_the_export_exits_3(self) -> None:
        self.assertEqual(self._verify(ballot_receipt_code="0" * 64)[0], 3)

    def test_unset_ranking_is_incomplete_not_a_pass(self) -> None:
        code, _out = self._verify(my_ranking="")
        self.assertEqual(code, 4)

    def test_recomputed_chain_with_a_different_head_than_the_attested_close_fails(self) -> None:
        # A rewrite that recomputes every later chain hash is self-consistent; only the attested head exposes it.
        rewritten = Published(checkpoint_after=0)
        rewritten.ballots[1]["ranking"] = ["bob"]
        rewritten.ballots[1]["ranking_candidate_ids"] = [2]
        rewritten.ballots[1]["ballot_hash"] = "ab" * 32
        rewritten.rechain(from_index=1)
        code, out = self._verify(rewritten, audit=self.published.audit, export=rewritten.export, ballot=0)
        self.assertEqual(code, 1, out)
        self.assertIn("not the one in the attested election_closed event", out)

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
        code, out = self._verify()
        self.assertEqual(code, 1)
        self.assertIn("does not match its digest", out)

    def test_export_manifest_that_differs_from_the_attested_one_fails(self) -> None:
        # A copy of its own: the fixture shares one dict between the summary and the attested event.
        self.published.audit["election"]["config_manifest"] = {**self.published.manifest, "quorum": 0}
        code, out = self._verify()
        self.assertEqual(code, 1)
        self.assertIn("differs from the attested one", out)

    def test_genesis_not_derived_from_the_manifest_fails(self) -> None:
        # Both files and the chain agree on the genesis; only the manifest digest says it is the wrong one.
        published = self.published
        published.genesis = election_genesis_chain_hash(ELECTION_ID)
        published.event("election_started")["payload"]["genesis_chain_hash"] = published.genesis
        published.audit["genesis_hash"] = published.export["genesis_hash"] = published.genesis
        self._republished(published)

        code, out = self._verify(published)

        self.assertEqual(code, 1, out)
        self.assertIn("not derived from the attested manifest", out)

    def test_downgrading_a_v2_election_to_the_legacy_genesis_fails(self) -> None:
        legacy_genesis = election_genesis_chain_hash(ELECTION_ID)
        downgraded = Published(version=1)
        started = self.published.event("election_started")["payload"]
        downgraded.event("election_started")["payload"] = started
        downgraded.restamp("election_started")
        self.assertEqual(downgraded.genesis, legacy_genesis)
        code, _out = self._verify(downgraded)
        self.assertEqual(code, 1)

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
                final_chain_head="",
                my_current_ledger_hash="",
                my_ranking="bob,alice",
                my_weight=1,
            )
        self.assertEqual(code, 4)
        self.assertNotIn("Chain integrity verified", out.getvalue())

    # H3: the chain covers rankings and weights.

    def test_a_rewritten_ranking_with_unchanged_hashes_fails(self) -> None:
        self.published.ballots[1]["ranking"] = ["bob"]
        self.published.ballots[1]["ranking_candidate_ids"] = [2]

        code, out = self._verify()

        self.assertEqual(code, 1, out)

    def test_an_inflated_weight_with_unchanged_hashes_fails(self) -> None:
        self.published.ballots[2]["weight"] = 50
        self.assertEqual(self._verify(ballot=0)[0], 1)

    def test_ranking_names_must_be_the_manifest_names_of_the_ranked_ids(self) -> None:
        self.published.ballots[1]["ranking"] = ["bob"]  # the id still says alice
        self.assertEqual(self._verify()[0], 1)

    def test_a_ranking_id_outside_the_manifest_fails(self) -> None:
        # Rechained and republished, so that only the manifest can tell the id is not a candidate's.
        self.published.ballots[1]["ranking_candidate_ids"] = [99]
        self._republished(self.published)

        code, out = self._verify()

        self.assertEqual(code, 1, out)
        self.assertIn("not in the attested manifest: [99]", out)

    # M2: what the chain may hold is bounded by the manifest.

    def _republished(self, published: Published) -> Published:
        """After rows were appended: the files agree on the new head, as a forger's would."""
        published.rechain()
        published.audit["chain_head"] = published.head
        published.event("election_closed")["payload"]["chain_head"] = published.head
        published.restamp("election_closed")
        return published

    def test_more_counted_ballots_than_credentials_fail(self) -> None:
        published = Published(manifest={"credential_count": 2})
        self.assertEqual(self._verify(published)[0], 1)

    def test_more_counted_weight_than_was_issued_fails(self) -> None:
        published = Published(manifest={"eligible_weight_total": 5})
        self.assertEqual(self._verify(published)[0], 1)

    def test_a_duplicated_ballot_hash_fails_even_inside_the_limits(self) -> None:
        published = Published(manifest={"credential_count": 4, "eligible_weight_total": 7})
        duplicate = dict(published.ballots[0])
        published.ballots.append(duplicate)
        self._republished(published)

        code, out = self._verify(published, ballot=0)

        self.assertEqual(code, 1, out)
        self.assertIn("duplicate", out)

    # Supersession is chained: the counted set is what the chain implies.

    def test_a_revote_verifies_and_the_replaced_ballot_stays_out_of_the_count(self) -> None:
        published = Published(checkpoint_after=0)
        published.revote(replaced=0, by=2)
        self._republished(published)

        code, out = self._verify(published, ballot=2)

        self.assertEqual(code, 0, out)

    def test_a_counted_ballot_marked_superseded_by_an_unrelated_later_receipt_fails(self) -> None:
        self.published.ballots[1]["superseded_by"] = self.published.ballots[2]["ballot_hash"]
        self.published.ballots[1]["is_counted"] = False

        code, out = self._verify(ballot=0)

        self.assertEqual(code, 1, out)
        self.assertIn("superseded", out)

    def test_a_receipt_replaced_by_two_chained_rows_fails(self) -> None:
        published = Published(checkpoint_after=0)
        published.revote(replaced=0, by=1)
        published.ballots[2]["supersedes"] = published.ballots[0]["ballot_hash"]
        self._republished(published)

        code, out = self._verify(published, ballot=1)

        self.assertEqual(code, 1, out)
        self.assertIn("at most once", out)

    def test_a_row_replacing_a_later_receipt_fails(self) -> None:
        published = Published(checkpoint_after=0)
        published.revote(replaced=2, by=0)
        self._republished(published)

        code, out = self._verify(published, ballot=0)
        self.assertEqual(code, 1, out)
        self.assertIn("not earlier in the chain", out)

    def test_a_chained_revote_whose_flags_say_the_old_ballot_still_counts_fails(self) -> None:
        published = Published(checkpoint_after=0)
        published.revote(replaced=0, by=2)
        published.ballots[0]["superseded_by"] = None
        published.ballots[0]["is_counted"] = True
        self._republished(published)

        self.assertEqual(self._verify(published, ballot=2)[0], 1)

    def test_a_version_2_row_without_supersedes_fails(self) -> None:
        del self.published.ballots[1]["supersedes"]
        self.assertEqual(self._verify(ballot=0)[0], 1)

    # The winners of the tally are manifest candidates, and no more than the seats.

    def _tallied(self, elected: list[int]) -> Published:
        published = Published(checkpoint_after=0, manifest={"number_of_seats": 2})
        published.audit["audit_log"].append(_attested(event_type="tally_completed", payload={"elected": elected}))
        published.restamp("tally_completed")
        return published

    def test_winners_that_are_manifest_candidates_within_the_seats_verify(self) -> None:
        published = self._tallied([1, 2])
        published.audit["election"]["number_of_seats"] = 2
        code, out = self._verify(published)
        self.assertEqual(code, 0, out)

    def test_a_winner_that_is_not_a_manifest_candidate_fails(self) -> None:
        published = self._tallied([1, 99])
        published.audit["election"]["number_of_seats"] = 2
        code, out = self._verify(published)
        self.assertEqual(code, 1, out)
        self.assertIn("winner", out)

    def test_more_winners_than_seats_or_a_repeated_winner_fail(self) -> None:
        for elected, problem in (([1, 2, 1], "only 2 seats"), ([1, 1], "same winner twice")):
            published = self._tallied(elected)
            published.audit["election"]["number_of_seats"] = 2
            with self.subTest(elected=elected):
                code, out = self._verify(published)
                self.assertEqual(code, 1)
                self.assertIn(problem, out)

    # L1: auditor mode, exit codes, empty chains, the election summary.

    def test_auditor_mode_checks_the_chain_without_a_receipt_and_says_what_it_skipped(self) -> None:
        for receipt in ("", "your-ballot-receipt-code"):
            code, out = self._verify(ballot_receipt_code=receipt, previous_ledger_hash="", my_ranking="", my_weight=None)
            self.assertEqual(code, 0, out)
            self.assertIn("Not checked", out)
            self.assertIn("receipt", out)

    def test_auditor_mode_still_fails_a_broken_chain(self) -> None:
        self.published.ballots[1]["chain_hash"] = "9" * 64
        code, _out = self._verify(ballot_receipt_code="", previous_ledger_hash="", my_ranking="", my_weight=None)
        self.assertEqual(code, 1)

    def test_a_missing_receipt_does_not_hide_a_missing_audit_file(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            code = self.module.verify_chain(
                export=self.published.export,
                audit_data=None,
                election_id=ELECTION_ID,
                ballot_receipt_code="0" * 64,
                previous_ledger_hash="",
                final_chain_head="",
                my_current_ledger_hash="",
                my_ranking="alice",
                my_weight=1,
            )
        self.assertEqual(code, 3)
        self.assertIn("public-audit.json", out.getvalue())

    def test_attested_checkpoints_with_an_empty_chain_fail(self) -> None:
        published = self.published
        published.ballots.clear()
        published.rechain()
        published.audit["chain_head"] = published.head
        published.event("election_closed")["payload"]["chain_head"] = published.head
        published.restamp("election_closed")

        code, out = self._verify(published, ballot_receipt_code="", my_ranking="", my_weight=None)

        self.assertEqual(code, 1, out)
        self.assertIn("checkpoint", out)

    def test_election_summary_that_differs_from_the_manifest_fails(self) -> None:
        for field, value in (
            ("number_of_seats", 2),
            ("quorum", 99),
            ("exclusion_groups", [{"public_id": "g", "name": "g", "max_elected": 0, "candidate_ids": [1]}]),
        ):
            audit = copy.deepcopy(self.published.audit)
            audit["election"][field] = value
            code, out = self._verify(audit=audit)
            self.assertEqual(code, 1, field)
            self.assertIn(field, out)


    # What a forger can rewrite and re-derive: each of these is refused by one check, for the printed reason.

    def _audit_only(self, published: Published, **kwargs: Any) -> tuple[int, str]:
        """An auditor's run: no receipt of their own."""
        return self._verify(
            published,
            ballot_receipt_code="",
            previous_ledger_hash="",
            my_current_ledger_hash="",
            my_ranking="",
            my_weight=None,
            **kwargs,
        )

    def _assert_only_failure(self, code: int, out: str, reason: str) -> None:
        self.assertEqual(code, 1, out)
        self.assertIn(reason, out)
        self.assertIn("FAILED: 1 check(s) failed", out)

    def test_a_row_replacing_a_receipt_that_is_not_in_the_export_fails(self) -> None:
        published = Published(checkpoint_after=0)
        published.ballots[1]["supersedes"] = "ab" * 32
        self._republished(published)

        self._assert_only_failure(*self._audit_only(published), "replaces a receipt that is not in the export")

    def test_a_row_without_integer_ranking_ids_and_weight_fails(self) -> None:
        # The count limits add up integers only, so a weight written as a string would escape them.
        for field, value in (("weight", "50"), ("ranking_candidate_ids", [True])):
            with self.subTest(field=field):
                published = Published(checkpoint_after=0)
                published.ballots[1][field] = value
                self._republished(published)

                self._assert_only_failure(
                    *self._audit_only(published), "no integer ranking_candidate_ids and weight"
                )

    def test_a_row_without_a_receipt_fails(self) -> None:
        published = Published(checkpoint_after=0)
        published.ballots[2]["ballot_hash"] = ""
        self._republished(published)

        self._assert_only_failure(*self._audit_only(published), "ballot row missing ballot_hash")

    def test_broken_chain_links_are_named(self) -> None:
        def stray(published: Published, previous: str) -> dict[str, Any]:
            row = {**published.ballots[0], "ballot_hash": "ab" * 32, "previous_chain_hash": previous}
            row["chain_hash"] = published.next_chain_hash(
                previous=previous,
                ballot_hash=row["ballot_hash"],
                ranking_ids=row["ranking_candidate_ids"],
                weight=row["weight"],
                supersedes="",
            )
            return row

        for reason, damage in (
            # Nothing else looks at a row the walk from the genesis hash never reaches.
            ("not all ballots are reachable", lambda p: p.ballots.append(stray(p, "9" * 64))),
            ("missing previous_chain_hash", lambda p: p.ballots.append(stray(p, ""))),
            ("fork detected", lambda p: p.ballots.append(stray(p, p.ballots[0]["previous_chain_hash"]))),
            ("missing genesis linkage", lambda p: p.ballots[0].update(previous_chain_hash="9" * 64)),
            ("missing chain_hash", lambda p: p.ballots[1].update(chain_hash="")),
            ("ballots must be a list of objects", lambda p: p.ballots.append("a row")),
        ):
            with self.subTest(reason):
                published = Published(checkpoint_after=0)
                damage(published)

                code, out = self._audit_only(published)

                self.assertEqual(code, 1, out)
                self.assertIn(reason, out)

    def test_an_export_with_its_last_ballot_removed_fails(self) -> None:
        # Both files still publish the head of the whole chain; only walking the rows shows one is gone.
        self.published.ballots.pop()

        self._assert_only_failure(*self._audit_only(self.published), "chain head mismatch")

    def test_an_export_without_a_genesis_hash_or_head_fails_even_with_no_audit_file(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            code = self.module.verify_chain(
                export={"election_id": ELECTION_ID, "chain_version": 2, "ballots": []},
                audit_data=None,
                election_id=ELECTION_ID,
                ballot_receipt_code="",
                previous_ledger_hash="",
                final_chain_head="",
                my_current_ledger_hash="",
                my_ranking="",
                my_weight=None,
            )

        self._assert_only_failure(code, out.getvalue(), "no genesis_hash or chain_head")

    def test_a_version_1_export_with_a_wrong_genesis_hash_fails_even_with_no_audit_file(self) -> None:
        published = Published(version=1)
        published.genesis = published.export["genesis_hash"] = "9" * 64
        published.rechain()
        published.export["ballots"] = published.ballots
        out = io.StringIO()
        with redirect_stdout(out):
            code = self.module.verify_chain(
                export=published.export,
                audit_data=None,
                election_id=ELECTION_ID,
                ballot_receipt_code="",
                previous_ledger_hash="",
                final_chain_head="",
                my_current_ledger_hash="",
                my_ranking="",
                my_weight=None,
            )

        self._assert_only_failure(code, out.getvalue(), "not the original election genesis for a version 1 chain")

    def test_an_original_genesis_election_cannot_be_published_as_chain_version_2(self) -> None:
        # Version 2 rows chained from the old genesis, with no manifest to hold them against.
        published = Published(version=1)
        published.version = 2
        for row in published.ballots:
            row["supersedes"] = ""
        published.audit["chain_version"] = published.export["chain_version"] = 2
        self._republished(published)

        self._assert_only_failure(
            *self._audit_only(published), "the chain is not the original election genesis"
        )

    def test_two_attested_starts_fail(self) -> None:
        log = self.published.audit["audit_log"]
        log.insert(1, copy.deepcopy(log[0]))

        code, out = self._audit_only(self.published)

        self._assert_only_failure(code, out, "has 2 election_started events")

    def test_a_manifest_that_cannot_bound_the_chain_fails(self) -> None:
        for reason, published in (
            ("the manifest belongs to another election", Published(manifest={"election_id": ELECTION_ID + 1})),
            ("no integer credential_count", Published(manifest={"credential_count": "3"})),
            ("no integer eligible_weight_total", Published(manifest={"eligible_weight_total": None})),
        ):
            with self.subTest(reason):
                self._assert_only_failure(*self._audit_only(published), reason)

        published = Published()
        published.event("election_started")["payload"]["config_manifest"] = ["not", "an", "object"]
        published.restamp("election_started")
        self._assert_only_failure(*self._audit_only(published), "config_manifest is not an object")

    def test_a_tally_without_a_list_of_winners_fails(self) -> None:
        for elected in (None, "1"):
            with self.subTest(elected=elected):
                published = self._tallied(elected)
                published.audit["election"]["number_of_seats"] = 2

                self._assert_only_failure(*self._audit_only(published), "tally_completed has no list of winners")

    def test_the_script_reads_the_two_downloads_next_to_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ballots, audit = Path(tmp, "public-ballots.json"), Path(tmp, "public-audit.json")
            ballots.write_text(json.dumps(self.published.export))
            audit.write_text(json.dumps(self.published.audit))
            inputs: dict[str, object] = {
                "election_id": ELECTION_ID,
                "ballots_file": str(ballots),
                "audit_file": str(audit),
            }

            code, out = run_as_script("verify-ballot-chain.py", **inputs)
            self.assertEqual(code, 0, out)

            code, out = run_as_script("verify-ballot-chain.py", **inputs | {"audit_file": f"{tmp}/absent.json"})
            self.assertEqual(code, 4, out)
            self.assertIn("no public-audit.json", out)

            for path, content in ((audit, []), (ballots, [])):
                path.write_text(json.dumps(content))
                code, _out = run_as_script("verify-ballot-chain.py", **inputs)
                self.assertEqual(code, f"{path.name} must contain a JSON object")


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

    def _receipt(self, **typed: Any) -> tuple[int | str | None, str]:
        """Run the script with a receipt whose hash is that of the typed details, unless a hash is given."""
        inputs: dict[str, Any] = {
            "election_id": ELECTION_ID,
            "voting_credential": "cred-1",
            "candidate_ids_by_username": {"alice": 1, "bob": 2},
            "ranking": "bob,alice",
            "weight": 2,
            "submission_nonce": "n" * 32,
        } | typed
        inputs.setdefault(
            "expected_ballot_hash",
            Ballot.compute_hash(
                election_id=inputs["election_id"],
                credential_public_id=inputs["voting_credential"],
                ranking=[inputs["candidate_ids_by_username"][name] for name in inputs["ranking"].split(",")],
                weight=inputs["weight"],
                nonce=inputs["submission_nonce"],
            ),
        )
        return run_as_script("verify-ballot-hash.py", **inputs)

    def test_a_receipt_matches_only_the_details_it_was_made_from(self) -> None:
        code, out = self._receipt()
        self.assertEqual(code, 0, out)
        self.assertIn("MATCH: Hash verified", out)
        receipt_hash = re.search(r"Computed hash:\s+(\w+)", out)
        assert receipt_hash is not None

        code, out = self._receipt(weight=3, expected_ballot_hash=receipt_hash.group(1))
        self.assertEqual(code, 2, out)
        self.assertIn("MISMATCH", out)

    def test_details_no_receipt_can_have_are_refused_even_when_their_hash_matches(self) -> None:
        for message, typed in (
            ("election_id must be a positive integer", {"election_id": 0}),
            ("voting_credential must be set", {"voting_credential": " "}),
            ("ranking must be a list of candidate IDs", {"candidate_ids_by_username": {"alice": "1", "bob": "2"}}),
            ("weight must be a positive integer", {"weight": 0}),
            ("submission_nonce must be set", {"submission_nonce": ""}),
            ("expected_ballot_hash must be 64 characters", {"expected_ballot_hash": "ab" * 31}),
            ("expected_ballot_hash must be hex", {"expected_ballot_hash": "g" * 64}),
            ("expected_ballot_hash must be lowercase", {"expected_ballot_hash": "AB" * 32}),
        ):
            with self.subTest(message):
                code, _out = self._receipt(**typed)
                self.assertIsInstance(code, str)
                self.assertIn(message, str(code))
