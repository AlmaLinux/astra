import json
import uuid
from typing import Any

from django.contrib.auth.decorators import user_passes_test
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_http_methods

from core import signals as astra_signals
from core.cache_tools import inspect_default_cache
from core.elections_meek import tally_meek
from core.elections_sankey import build_sankey_flows
from core.text import normalize_str
from core.views_elections._helpers import _tally_round_marks, _tally_round_rows


@require_GET
@user_passes_test(lambda u: bool(u.is_superuser), login_url="/admin/login/")
def cache_debug_view(request):
    """Superuser-only cache inspection endpoint.

    This runs inside the live Django process, so it can see LocMemCache keys.
    """

    max_chars = normalize_str(request.GET.get("max_chars", "4000"))
    try:
        max_chars_i = int(max_chars)
    except ValueError:
        max_chars_i = 4000
    max_chars_i = max(0, min(max_chars_i, 50000))

    prefix = normalize_str(request.GET.get("prefix")) or None
    key = normalize_str(request.GET.get("key")) or None

    payload: dict[str, Any] = inspect_default_cache(prefix=prefix, key=key, max_chars=max_chars_i)

    return JsonResponse(payload)


def _wikipedia_example() -> tuple[int, list[dict[str, object]], list[dict[str, object]], int, dict[int, str], list[dict[str, object]]]:
    candidates = [
        {"id": 10, "name": "Orange", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000010")},
        {"id": 11, "name": "Pear", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000011")},
        {"id": 12, "name": "Strawberry", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000012")},
        {"id": 13, "name": "Cake", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000013")},
        {"id": 14, "name": "Chocolate", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000014")},
        {"id": 15, "name": "Hamburger", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000015")},
        {"id": 16, "name": "Chicken", "tiebreak_uuid": uuid.UUID("00000000-0000-0000-0000-000000000016")},
    ]
    ballots = [
        {"weight": 3, "ranking": [10, 11]},
        {"weight": 8, "ranking": [11, 12, 13]},
        {"weight": 1, "ranking": [12, 10, 11]},
        {"weight": 3, "ranking": [13, 14]},
        {"weight": 1, "ranking": [14, 13, 15]},
        {"weight": 4, "ranking": [15, 16]},
        {"weight": 3, "ranking": [16, 14, 15]},
    ]
    votes_cast = sum(int(ballot.get("weight") or 0) for ballot in ballots)
    candidate_name_by_id = {int(c["id"]): normalize_str(c.get("name")) for c in candidates}
    return 3, candidates, ballots, votes_cast, candidate_name_by_id, []

@require_GET
@user_passes_test(lambda u: bool(u.is_superuser), login_url="/admin/login/")
def sankey_debug_view(request: HttpRequest) -> HttpResponse:
    example = normalize_str(request.GET.get("example") or "wikipedia") or "wikipedia"
    if example != "wikipedia":
        return HttpResponseBadRequest("Unknown sankey example")

    seats, candidates, ballots, votes_cast, candidate_name_by_id, exclusions = _wikipedia_example()
    tally_result = tally_meek(seats=seats, ballots=ballots, candidates=candidates, exclusion_groups=exclusions)
    sankey_flows, elected_nodes, eliminated_nodes = build_sankey_flows(
        tally_result=tally_result,
        candidate_username_by_id=candidate_name_by_id,
        votes_cast=votes_cast,
    )

    # The same round tables as the election audit log page.
    rounds = tally_result["rounds"]
    round_rows = [
        {
            "round_label": f"Tally round {idx}",
            "summary_text": round_data["summary_text"],
            "audit_text": round_data["audit_text"],
            "rows": _tally_round_rows(
                round_data,
                elected_ids=elected_ids,
                eliminated_ids=eliminated_ids,
                candidate_username_by_id=candidate_name_by_id,
            ),
        }
        for idx, (round_data, (elected_ids, eliminated_ids)) in enumerate(
            zip(rounds, _tally_round_marks(rounds), strict=True), start=1
        )
    ]

    elected_labels: list[str] = []
    elected_obj = tally_result.get("elected")
    if isinstance(elected_obj, list):
        for cid_obj in elected_obj:
            try:
                cid = int(cid_obj)
            except (TypeError, ValueError):
                continue
            label = candidate_name_by_id.get(cid, "")
            if label:
                elected_labels.append(label)

    return render(
        request,
        "core/debug_sankey.html",
        {
            "example": "wikipedia",
            "example_label": "Wikipedia's example ballots, counted with the PRF Meek rule",
            "example_note": "Wikipedia's own whole-vote count of these ballots elects Cake instead of Strawberry.",
            "ballots": ballots,
            "candidates": candidates,
            "seats": seats,
            "votes_cast": votes_cast,
            "sankey_flows": sankey_flows,
            "sankey_elected_nodes": elected_nodes,
            "sankey_eliminated_nodes": eliminated_nodes,
            "debug_rounds": round_rows,
            "tally_elected_labels": elected_labels,
            "tally_result": tally_result,
        },
    )


@require_http_methods(["GET"])
@user_passes_test(lambda u: bool(u.is_superuser), login_url="/admin/login/")
def signals_log_debug_view(request: HttpRequest) -> HttpResponse:
    """Show recent signal emissions from the in-process ring buffer.

    Per-process and ephemeral: this data is not shared across workers and is
    cleared on process restart.
    """

    from core.signal_debug import get_signal_log

    log = get_signal_log()
    return render(
        request,
        "core/debug_signals_log.html",
        {
            "log": log,
            "event_keys": sorted(astra_signals.CANONICAL_SIGNALS.keys()),
        },
    )


@require_http_methods(["POST"])
@user_passes_test(lambda u: bool(u.is_superuser), login_url="/admin/login/")
def signals_send_debug_view(request: HttpRequest) -> JsonResponse:
    """Manually dispatch a debug signal by canonical event key."""

    event_key = normalize_str(request.POST.get("event_key"))
    signal = astra_signals.CANONICAL_SIGNALS.get(event_key)
    if signal is None:
        return JsonResponse(
            {"error": "Unknown event key.", "event_key": event_key},
            status=400,
        )

    extra_kwargs: dict[str, Any] = {}
    kwargs_json_raw = normalize_str(request.POST.get("kwargs_json"))
    if kwargs_json_raw:
        try:
            parsed = json.loads(kwargs_json_raw)
        except json.JSONDecodeError as exc:
            return JsonResponse({"error": f"Invalid JSON in kwargs: {exc}"}, status=400)
        if not isinstance(parsed, dict):
            return JsonResponse({"error": "kwargs_json must be a JSON object."}, status=400)
        extra_kwargs = parsed

    actor = request.user.get_username() if request.user.is_authenticated else ""
    payload: dict[str, Any] = {
        "actor": actor,
        "debug": True,
        "event_key": event_key,
    }
    # User-supplied kwargs override defaults (actor, event_key); debug=True is always forced.
    payload.update(extra_kwargs)
    payload["debug"] = True

    signal.send(sender=type(request.user), **payload)

    return JsonResponse({"event_key": event_key, "kwargs": sorted(payload.keys())})
