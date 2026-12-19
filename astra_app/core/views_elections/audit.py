"""Election audit log, public ballots, and public audit data exports."""

import datetime
from decimal import Decimal, InvalidOperation

from django.core.cache import cache
from django.db.models import Count, Max, Min, Sum
from django.db.models.functions import TruncDate
from django.http import Http404, HttpRequest, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_GET

from core import elections_services
from core.api_pagination import paginate
from core.elections_sankey import build_sankey_flows
from core.elections_services import candidate_username_by_id_map
from core.models import AuditLogEntry, Ballot, Candidate, Election
from core.permissions import ASTRA_ADD_ELECTION
from core.views_elections._helpers import (
    _candidate_ids,
    _elected_candidate_display,
    _get_active_election,
    _load_candidate_users,
    _tally_elected_ids,
)
from core.views_utils import json_get_only

# Ballots listed per day in a manager's daily ballot summary.
_BALLOT_PREVIEW_LIMIT = 50

# Lets Cloudflare and browsers absorb repeated downloads of the anonymous exports.
_PUBLIC_EXPORT_MAX_AGE_SECONDS = 60


def _finished_election(election_id: int, *, fields: list[str] | None = None) -> Election:
    """Load an active election whose voting has ended, or raise Http404."""
    election = _get_active_election(election_id, fields=fields)
    if election.status not in {Election.Status.closed, Election.Status.tallied}:
        raise Http404
    return election


@require_GET
@cache_control(public=True, max_age=_PUBLIC_EXPORT_MAX_AGE_SECONDS)
def election_public_ballots(request, election_id: int):
    election = _finished_election(
        election_id,
        fields=["id", "status", "public_ballots_file", "chain_version", "config_manifest", "number_of_seats", "quorum"],
    )

    if election.public_ballots_file:
        return redirect(election.public_ballots_file.url)

    # Fallback when the file was never stored; ballots are final once closed, so one cached build serves all.
    return JsonResponse(
        cache.get_or_set(
            f"public-ballots-export:{election.id}",
            lambda: elections_services.build_public_ballots_export(election=election),
        )
    )


@require_GET
@cache_control(public=True, max_age=_PUBLIC_EXPORT_MAX_AGE_SECONDS)
def election_public_audit(request, election_id: int):
    election = _finished_election(
        election_id,
        fields=["id", "status", "number_of_seats", "quorum", "tally_result", "chain_version", "config_manifest"],
    )
    return JsonResponse(elections_services.cached_public_audit_export(election=election))


def _serialize_audit_log_payload_for_api(
    *,
    event_type: str,
    payload: dict[str, object],
    can_manage_elections: bool,
) -> dict[str, object]:
    match event_type:
        case "election_end_extended":
            allowed_keys = {
                "previous_end_datetime",
                "new_end_datetime",
                "quorum_percent",
                "required_participating_voter_count",
                "required_participating_vote_weight_total",
                "participating_voter_count",
                "participating_vote_weight_total",
            }
            return {key: payload[key] for key in allowed_keys if key in payload}
        case "quorum_reached":
            allowed_keys = {
                "quorum_percent",
                "required_participating_voter_count",
                "required_participating_vote_weight_total",
                "participating_voter_count",
                "participating_vote_weight_total",
                "eligible_voter_count",
            }
            return {key: payload[key] for key in allowed_keys if key in payload}
        case "election_started":
            serialized: dict[str, object] = {}
            for key in ("automation", "scheduled_for", "transitioned_at", "actor"):
                if key in payload and (key != "actor" or payload[key] == "operations_hourly"):
                    serialized[key] = payload[key]
            if "genesis_chain_hash" in payload:
                serialized["genesis_chain_hash"] = payload["genesis_chain_hash"]
            candidates = payload.get("candidates")
            if isinstance(candidates, list):
                serialized["candidates"] = [
                    {
                        "id": candidate.get("id"),
                        "freeipa_username": candidate.get("freeipa_username"),
                        "tiebreak_uuid": candidate.get("tiebreak_uuid"),
                    }
                    for candidate in candidates
                    if isinstance(candidate, dict)
                ]
            return serialized
        case "chain_head_checkpoint":
            return {"chain_head": payload["chain_head"]}
        case "election_closed":
            serialized = {"chain_head": payload["chain_head"]} if "chain_head" in payload else {}
            for key in ("automation", "scheduled_for", "transitioned_at", "actor"):
                if key in payload and (key != "actor" or payload[key] == "operations_hourly"):
                    serialized[key] = payload[key]
            if not can_manage_elections:
                if "credentials_affected" in payload:
                    serialized["credentials_affected"] = bool(payload["credentials_affected"])
                if "emails_scrubbed" in payload:
                    serialized["emails_scrubbed"] = bool(payload["emails_scrubbed"])
            return serialized
        case "election_auto_end_deferred_quorum" if can_manage_elections:
            return {key: payload[key] for key in ("scheduled_for", "quorum_percent") if key in payload}
        case "election_anonymized":
            allowed_keys = {"credentials_affected", "emails_scrubbed", "scrub_anomaly"}
            return {key: payload[key] for key in allowed_keys if key in payload}
        case "tally_round":
            # Numbers the round in the timeline.
            return {key: payload[key] for key in ("round", "iteration") if isinstance(payload.get(key), int)}
        case _:
            return {}


def _entry_payload(entry: AuditLogEntry) -> dict[str, object]:
    return entry.payload if isinstance(entry.payload, dict) else {}


def _by_candidate_id(value: object) -> dict[int, str]:
    """A tally payload's ``{candidate id: decimal string}`` mapping, skipping malformed keys."""
    result: dict[int, str] = {}
    if isinstance(value, dict):
        for raw_id, number in value.items():
            try:
                result[int(raw_id)] = str(number)
            except (TypeError, ValueError):
                continue
    return result


def _elected_users(elected_ids: list[int], *, candidate_username_by_id: dict[int, str]) -> list[dict[str, str]]:
    """Display names of the elected candidates, loading only their FreeIPA users."""
    return _elected_candidate_display(
        elected_ids,
        candidate_username_by_id=candidate_username_by_id,
        users_by_username=_load_candidate_users(
            {candidate_username_by_id[cid] for cid in elected_ids if cid in candidate_username_by_id}
        ),
    )


def _tally_round_rows(
    payload: dict[str, object],
    *,
    elected_ids: set[int],
    candidate_username_by_id: dict[int, str],
) -> list[dict[str, object]]:
    """One row per candidate still counted in a tally round, highest retained total first."""
    retained_totals = _by_candidate_id(payload.get("retained_totals"))
    retention_factors = _by_candidate_id(payload.get("retention_factors"))
    eliminated = payload.get("eliminated")
    eliminated_id = eliminated if isinstance(eliminated, int) else None

    def sort_key(cid: int) -> tuple[Decimal, str]:
        try:
            retained = Decimal(retained_totals[cid])
        except InvalidOperation:
            retained = Decimal(0)
        return (retained, candidate_username_by_id.get(cid, str(cid)).lower())

    return [
        {
            "candidate_id": cid,
            "candidate_username": candidate_username_by_id.get(cid, ""),
            "retained_total": retained_totals[cid],
            "retention_factor": retention_factors.get(cid, ""),
            "is_elected": cid in elected_ids,
            "is_eliminated": cid == eliminated_id,
        }
        for cid in sorted(retained_totals, key=sort_key, reverse=True)
    ]


def _audit_log_page(
    request: HttpRequest,
    *,
    election: Election,
    can_manage_elections: bool,
) -> tuple[list[dict[str, object]], dict[str, object]]:
    """One page of the election's audit timeline, newest first, and its pagination payload.

    Managers also see the non-public events, plus one item per day of ballot submissions.
    """
    candidate_username_by_id = candidate_username_by_id_map(
        Candidate.objects.filter(election=election).only("id", "freeipa_username")
    )

    audit_qs = AuditLogEntry.objects.filter(election=election)
    if not can_manage_elections:
        audit_qs = audit_qs.filter(is_public=True).exclude(event_type="quorum_reached")
    ballot_qs = audit_qs.filter(event_type="ballot_submitted")

    entries = list(
        audit_qs.exclude(event_type="ballot_submitted")
        .only("id", "timestamp", "event_type", "payload", "is_public")
        .order_by("timestamp", "id")
    )

    def round_order_key(entry: AuditLogEntry) -> tuple[int, int, datetime.datetime, int]:
        payload = _entry_payload(entry)
        if isinstance(payload.get("round"), int):
            return (0, payload["round"], entry.timestamp, entry.id)
        if isinstance(payload.get("iteration"), int):
            return (1, payload["iteration"], entry.timestamp, entry.id)
        return (2, 0, entry.timestamp, entry.id)

    # Each tally round marks everyone elected up to and including that round.
    elected_by_round_id: dict[int, set[int]] = {}
    elected_so_far: set[int] = set()
    for entry in sorted((e for e in entries if e.event_type == "tally_round"), key=round_order_key):
        elected_so_far.update(_candidate_ids(_entry_payload(entry).get("elected")))
        elected_by_round_id[entry.id] = set(elected_so_far)

    timeline: list[AuditLogEntry | dict[str, object]] = [*entries]
    if can_manage_elections:
        timeline.extend(
            ballot_qs.annotate(day=TruncDate("timestamp"))
            .values("day")
            .annotate(ballots_count=Count("id"), first_timestamp=Min("timestamp"), last_timestamp=Max("timestamp"))
            .order_by("day")
        )
    timeline.sort(
        key=lambda item: (item["last_timestamp"], 0) if isinstance(item, dict) else (item.timestamp, item.id),
        reverse=True,
    )

    page_obj, pagination = paginate(timeline, request.GET.get("page"), 60)

    items: list[dict[str, object]] = []
    for item in page_obj.object_list:
        if isinstance(item, dict):
            day: datetime.date = item["day"]
            ballot_entries = [
                {
                    "timestamp": row.timestamp.isoformat(),
                    "ballot_hash": str(_entry_payload(row).get("ballot_hash") or "").strip(),
                    "supersedes_ballot_hash": str(_entry_payload(row).get("supersedes_ballot_hash") or "").strip()
                    or None,
                }
                for row in ballot_qs.filter(timestamp__date=day)
                .only("timestamp", "payload")
                .order_by("timestamp", "id")[:_BALLOT_PREVIEW_LIMIT]
            ]
            items.append(
                {
                    "timestamp": item["last_timestamp"].isoformat(),
                    "event_type": "ballots_submitted_summary",
                    "payload": {},
                    "ballot_date": day.isoformat(),
                    "ballots_count": item["ballots_count"],
                    "first_timestamp": item["first_timestamp"].isoformat(),
                    "last_timestamp": item["last_timestamp"].isoformat(),
                    "ballot_entries": ballot_entries,
                    "ballots_preview_truncated": item["ballots_count"] > len(ballot_entries),
                    "ballots_preview_limit": _BALLOT_PREVIEW_LIMIT,
                }
            )
            continue

        payload = _entry_payload(item)
        event_type = item.event_type or "unknown"
        event: dict[str, object] = {
            "timestamp": item.timestamp.isoformat(),
            "event_type": event_type,
            "payload": _serialize_audit_log_payload_for_api(
                event_type=event_type,
                payload=payload,
                can_manage_elections=can_manage_elections,
            ),
        }
        if event_type == "tally_round":
            event["round_rows"] = _tally_round_rows(
                payload,
                elected_ids=elected_by_round_id.get(item.id, set()),
                candidate_username_by_id=candidate_username_by_id,
            )
            event["summary_text"] = str(payload.get("summary_text") or "").strip()
            event["audit_text"] = str(payload.get("audit_text") or "").strip()
        elif event_type == "tally_completed":
            event["elected_users"] = _elected_users(
                _candidate_ids(payload.get("elected")),
                candidate_username_by_id=candidate_username_by_id,
            )
        items.append(event)

    return items, pagination


def _audit_summary(election: Election) -> dict[str, object]:
    """Ballot totals and the tally outcome, with the vote-transfer (sankey) flows once tallied."""
    candidate_username_by_id = candidate_username_by_id_map(
        Candidate.objects.filter(election=election).only("id", "freeipa_username")
    )

    ballot_agg = Ballot.objects.for_election(election=election).final().aggregate(
        ballots=Count("id"),
        weight_total=Sum("weight"),
    )
    votes_cast = int(ballot_agg.get("weight_total") or 0)
    tally_result = election.tally_result or {}

    sankey_flows: list[dict[str, object]] = []
    sankey_elected_nodes: list[str] = []
    sankey_eliminated_nodes: list[str] = []
    if election.status == Election.Status.tallied:
        sankey_flows, sankey_elected_nodes, sankey_eliminated_nodes = build_sankey_flows(
            tally_result=tally_result,
            candidate_username_by_id=candidate_username_by_id,
            votes_cast=votes_cast,
        )

    elected_ids, empty_seats = _tally_elected_ids(election)
    return {
        "ballots_cast": int(ballot_agg.get("ballots") or 0),
        "votes_cast": votes_cast,
        "quota": tally_result.get("quota"),
        "empty_seats": empty_seats,
        "tally_elected_users": _elected_users(elected_ids, candidate_username_by_id=candidate_username_by_id),
        "sankey_flows": sankey_flows,
        "sankey_elected_nodes": sankey_elected_nodes,
        "sankey_eliminated_nodes": sankey_eliminated_nodes,
    }


@require_GET
def election_audit_log(request, election_id: int):
    """Render a human-readable election audit log.

    This page is meant to improve transparency and auditability by presenting
    the election's public audit events (and, for election managers, private
    events as well) in a chronological timeline.
    """
    election = _finished_election(election_id)
    return render(request, "core/election_audit_log.html", {"election": election})


@json_get_only
def election_audit_log_api(request: HttpRequest, election_id: int) -> JsonResponse:
    election = _finished_election(election_id)
    items, pagination = _audit_log_page(
        request,
        election=election,
        can_manage_elections=request.user.has_perm(ASTRA_ADD_ELECTION),
    )
    return JsonResponse({"audit_log": {"items": items, "pagination": pagination}})


@json_get_only
def election_audit_summary_api(request: HttpRequest, election_id: int) -> JsonResponse:
    election = _finished_election(election_id)
    return JsonResponse({"summary": _audit_summary(election)})
