from collections.abc import Sequence

from core.election_chain import (
    CHAIN_VERSION_CONFIG_ANCHOR,
    CONFIG_MANIFEST_VERSION,
)
from core.elections_meek import (
    MEEK_DEFAULT_EPSILON,
    MEEK_DEFAULT_MAX_ITERATIONS,
    MEEK_DEFAULT_TIE_TOLERANCE,
)
from core.models import (
    Candidate,
    Election,
    ExclusionGroup,
    ExclusionGroupCandidate,
    VotingCredential,
)

ELECTION_TALLY_ALGORITHM_NAME = "Meek STV (High-Precision Variant)"
# 2.0: exact fit and elimination respect exclusion group caps (083); reference Meek quota and
# surplus stopping rule (084). Tallies stored under 1.0 are not reproducible with this code.
ELECTION_TALLY_ALGORITHM_VERSION = "2.0"
ELECTION_TALLY_ALGORITHM_SPEC_DOC = "docs/runbooks/meek-stv-elections.md"
# Versions with a page at /elections/algorithm/<version>/. Elections counted with 1.0 stay published.
ELECTION_ALGORITHM_VERSIONS = ("1.0", "2.0")


def candidate_username_by_id_map(*, election: Election) -> dict[int, str]:
    """{candidate_id: username} as the count sees it (the manifest for a version 2 election), skipping blanks.

    Every page and export that names the candidates of a result uses this, so none of them can
    show a name the attested manifest does not carry.
    """
    return {
        candidate["id"]: candidate["freeipa_username"]
        for candidate in election_count_config(election=election)["candidates"]
        if candidate["freeipa_username"]
    }


def current_tally_rule() -> dict[str, object]:
    """The tally rule this code implements: what a new manifest attests and what older elections count with."""
    return {
        "algorithm": ELECTION_TALLY_ALGORITHM_NAME,
        "algorithm_version": ELECTION_TALLY_ALGORITHM_VERSION,
        "specification": ELECTION_TALLY_ALGORITHM_SPEC_DOC,
        "epsilon": str(MEEK_DEFAULT_EPSILON),
        "max_iterations": MEEK_DEFAULT_MAX_ITERATIONS,
        "tie_tolerance": str(MEEK_DEFAULT_TIE_TOLERANCE),
    }


def election_algorithm(*, election: Election) -> dict[str, str]:
    """The name, version and (when it has one) tie tolerance of the rules that count or will count this election.

    A tallied election reports what its stored result says; one tallied before results carried a
    version was counted with 1.0. Every other election reports its count configuration's rule.
    """
    if election.status == Election.Status.tallied:
        stored = (election.tally_result or {}).get("algorithm") or {}
        info = {
            "name": stored.get("name") or ELECTION_TALLY_ALGORITHM_NAME,
            "version": stored.get("version") or "1.0",
        }
        if stored.get("tie_tolerance"):
            info["tie_tolerance"] = stored["tie_tolerance"]
        return info
    rule = election_count_config(election=election)["tally_rule"]
    info = {"name": rule["algorithm"], "version": rule["algorithm_version"]}
    if rule.get("tie_tolerance"):
        info["tie_tolerance"] = rule["tie_tolerance"]
    return info


def build_config_manifest(*, election: Election, credentials: Sequence[VotingCredential]) -> dict[str, object]:
    """The count configuration an election's chain is anchored to.

    Committed in the attested ``election_started`` entry (so the DB alone cannot change it
    afterwards) and stored on the election; the tally and the exports read it back from there.
    ``credential_count`` and ``eligible_weight_total`` bound what the chain may hold: a verifier
    rejects more counted ballots, or more counted weight, than were issued. Deliberately
    left out: the name, description and url (editable after the start, so a binding commitment to
    them would go stale) and everything that does not decide the count (dates, nominators).
    """
    return {
        "version": CONFIG_MANIFEST_VERSION,
        "election_id": election.id,
        "number_of_seats": election.number_of_seats,
        "quorum": election.quorum,
        "credential_count": len(credentials),
        "eligible_weight_total": sum(credential.weight for credential in credentials),
        "tally_rule": current_tally_rule(),
        "candidates": [
            {"id": candidate.id, "freeipa_username": candidate.freeipa_username, "tiebreak_uuid": str(candidate.tiebreak_uuid)}
            for candidate in Candidate.objects.filter(election=election).order_by("id")
        ],
        "exclusion_groups": election_exclusion_groups(election=election),
    }


def election_count_config(*, election: Election) -> dict[str, object]:
    """The seats, quorum, candidates and exclusion groups the tally counts and the exports publish.

    A version 2 election reads them from its stored manifest, so the count, the exports and the
    pages show what the chain was anchored to rather than whatever the rows say now (a database
    writer could change the rows, not the attested manifest). The earlier ones read the rows and
    count with the current tally rule.
    """
    if election.chain_version == CHAIN_VERSION_CONFIG_ANCHOR:
        return election.config_manifest
    return {
        "number_of_seats": election.number_of_seats,
        "quorum": election.quorum,
        "candidates": [
            {
                "id": candidate.id,
                "freeipa_username": candidate.freeipa_username,
                "tiebreak_uuid": str(candidate.tiebreak_uuid),
            }
            for candidate in Candidate.objects.filter(election=election).order_by("id")
        ],
        "exclusion_groups": election_exclusion_groups(election=election),
        "tally_rule": current_tally_rule(),
    }


def election_exclusion_groups(*, election: Election) -> list[dict[str, object]]:
    """Exclusion groups as the tally consumes them and the audit export publishes them."""
    candidate_ids_by_group_id: dict[int, list[int]] = {}
    for group_id, candidate_id in ExclusionGroupCandidate.objects.filter(
        exclusion_group__election=election
    ).order_by("id").values_list("exclusion_group_id", "candidate_id"):
        candidate_ids_by_group_id.setdefault(group_id, []).append(candidate_id)

    return [
        {
            "public_id": str(group.public_id),
            "name": group.name,
            "max_elected": group.max_elected,
            "candidate_ids": candidate_ids_by_group_id.get(group.id, []),
        }
        for group in ExclusionGroup.objects.filter(election=election).order_by("id")
    ]
