"""Where an election's ballot chain starts, and the metadata both public exports carry about it.

Chain version 1 (every election started before the manifest existed) starts at a hash of the
election id. Version 2 starts at ``election_chain_anchor_hash`` over a digest of the election's
count configuration (the config manifest, see ``elections_services.manifest.build_config_manifest``), which
is committed in the attested ``election_started`` entry. Both rules stay supported so that past
elections keep verifying.
"""

import datetime
import json
from hashlib import sha256

from core.models import Election
from core.tokens import election_chain_anchor_hash, election_chain_next_hash, election_genesis_chain_hash

CHAIN_VERSION_LEGACY = 1
CHAIN_VERSION_CONFIG_ANCHOR = 2
CONFIG_MANIFEST_VERSION = 1
CHAIN_ROOT_KIND_LEGACY = "legacy_genesis"
CHAIN_ROOT_KIND_CONFIG_ANCHOR = "config_anchor_v2"


def config_manifest_sha256(manifest: dict[str, object]) -> str:
    """Digest of the manifest's canonical JSON; the verifier scripts recompute it the same way."""
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256(canonical).hexdigest()


def ballot_content_sha256(*, ranking: list[int], weight: int, supersedes: str) -> str:
    """Digest of what a ballot counts as: its ranking (candidate ids, in order), its weight and the
    receipt it replaces ("" for a voter's first ballot), which fixes the counted set.

    ``verify-ballot-chain.py`` recomputes it from the ballots export (``compute_content_digest``).
    """
    canonical = json.dumps(
        {"ranking": ranking, "supersedes": supersedes, "weight": weight}, sort_keys=True, separators=(",", ":")
    )
    return sha256(canonical.encode("utf-8")).hexdigest()


def next_chain_hash(
    *,
    election: Election,
    previous_chain_hash: str,
    ballot_hash: str,
    ranking: list[int],
    weight: int,
    supersedes: str,
) -> str:
    """The chain hash of the election's next ballot.

    Version 1 chains only the receipt hash, which needs the secret nonce and credential id to
    check, so rankings, weights and supersession were not covered. Version 2 also chains
    ``ballot_content_sha256``, so changing a stored ranking, weight or replaced receipt breaks every
    hash after it. Must match
    ``compute_chain_hash`` in ``static/verify-ballot-chain.py``.
    """
    if election.chain_version != CHAIN_VERSION_CONFIG_ANCHOR:
        return election_chain_next_hash(previous_chain_hash=previous_chain_hash, ballot_hash=ballot_hash)
    content = ballot_content_sha256(ranking=ranking, weight=weight, supersedes=supersedes)
    return sha256(f"{previous_chain_hash}:{ballot_hash}:{content}".encode()).hexdigest()


def election_genesis_hash(*, election: Election) -> str:
    """The hash the election's first ballot chains from."""
    if election.chain_version == CHAIN_VERSION_CONFIG_ANCHOR:
        return election_chain_anchor_hash(
            election_id=election.id,
            config_manifest_sha256=config_manifest_sha256(election.config_manifest),
        )
    return election_genesis_chain_hash(election.id)


def election_root_metadata(
    *, election: Election, chain_head: str | None, published_at: datetime.datetime
) -> dict[str, object]:
    """Fields that tie a public export to one election and one chain.

    Both public files carry them so a verifier can reject a pair that mixes elections, chain
    versions or snapshots instead of trusting that two downloads belong together.
    """
    genesis_hash = election_genesis_hash(election=election)
    return {
        "election_id": election.id,
        "chain_version": election.chain_version,
        "chain_root_kind": (
            CHAIN_ROOT_KIND_CONFIG_ANCHOR
            if election.chain_version == CHAIN_VERSION_CONFIG_ANCHOR
            else CHAIN_ROOT_KIND_LEGACY
        ),
        "genesis_hash": genesis_hash,
        "chain_head": chain_head or genesis_hash,
        "published_at": published_at.astimezone(datetime.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    }
