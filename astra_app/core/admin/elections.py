from collections.abc import Callable
from typing import Any, override

from django.contrib import admin, messages
from django.http import HttpRequest

from core.elections_services import ElectionError
from core.elections_services.close_tally import (
    close_election,
    hide_election,
    tally_election,
)

from ..models import (
    Candidate,
    Election,
    ExclusionGroup,
    ExclusionGroupCandidate,
)


def _is_started(election: Election | None) -> bool:
    """A started election's count configuration is frozen; the models enforce it, the admin hides the controls."""
    return election is not None and election.status != Election.Status.draft


class CandidateInline(admin.TabularInline):
    model = Candidate
    extra = 0
    fields = ("freeipa_username", "nominated_by", "url", "description")
    ordering = ("freeipa_username", "id")

    @override
    def get_readonly_fields(self, request: HttpRequest, obj: Election | None = None) -> tuple[str, ...]:
        if _is_started(obj):
            return ("freeipa_username", "nominated_by")
        return super().get_readonly_fields(request, obj)

    @override
    def has_add_permission(self, request: HttpRequest, obj: Election | None = None) -> bool:
        return not _is_started(obj) and super().has_add_permission(request, obj)

    @override
    def has_delete_permission(self, request: HttpRequest, obj: Election | None = None) -> bool:
        return not _is_started(obj) and super().has_delete_permission(request, obj)


@admin.register(Election)
class ElectionAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "status",
        "url",
        "start_datetime",
        "end_datetime",
        "number_of_seats",
    )
    list_filter = ("status",)
    search_fields = ("name",)
    inlines = (CandidateInline,)
    actions = (
        "close_elections_action",
        "tally_elections_action",
        "hide_elections_from_users_action",
    )
    # Results, artefacts and the chain root are written by the lifecycle code, never by hand.
    readonly_fields = (
        "status",
        "tally_result",
        "public_ballots_file",
        "artifacts_generated_at",
        "chain_version",
        "config_manifest",
    )

    # What voters see; changing it cannot move the count. The Vue editor only opens drafts,
    # so the admin is the only place to fix these on a started election.
    _EDITABLE_AFTER_START = frozenset({"name", "description", "url"})

    @override
    def get_readonly_fields(self, request: HttpRequest, obj: Election | None = None) -> tuple[str, ...]:
        readonly = super().get_readonly_fields(request, obj)
        if not _is_started(obj):
            return readonly
        frozen = (
            field.name
            for field in Election._meta.fields
            if field.editable and not field.primary_key and field.name not in self._EDITABLE_AFTER_START
        )
        return tuple(dict.fromkeys((*readonly, *frozen)))

    @override
    def has_delete_permission(self, request: HttpRequest, obj: Election | None = None) -> bool:
        # A started election's rows are the audit trail; "Hide election(s) from users" is its soft delete.
        return not _is_started(obj) and super().has_delete_permission(request, obj)

    @override
    def get_actions(self, request: HttpRequest) -> dict[str, Any]:
        actions = super().get_actions(request)
        # A bulk delete is a queryset delete: it would skip the started-election check.
        actions.pop("delete_selected", None)
        return actions

    def _run_election_action(self, request: HttpRequest, queryset, *, action_fn: Callable, success_verb: str) -> None:
        """Shared boilerplate for election admin actions that apply a function per election."""
        actor_username = request.user.username
        for election in queryset:
            try:
                action_fn(election=election, actor=actor_username)
            except ElectionError as exc:
                self.message_user(request, f"{election}: {exc}", level=messages.ERROR)
                continue
            self.message_user(request, f"{election}: {success_verb}.", level=messages.SUCCESS)

    def close_elections_action(self, request: HttpRequest, queryset) -> None:
        self._run_election_action(request, queryset, action_fn=close_election, success_verb="closed")

    close_elections_action.short_description = "Close election(s)"  # type: ignore[attr-defined]

    def tally_elections_action(self, request: HttpRequest, queryset) -> None:
        self._run_election_action(request, queryset, action_fn=tally_election, success_verb="tallied")

    tally_elections_action.short_description = "Tally election(s)"  # type: ignore[attr-defined]

    def hide_elections_from_users_action(self, request: HttpRequest, queryset) -> None:
        self._run_election_action(
            request, queryset, action_fn=hide_election, success_verb="hidden from users (all stored data is kept)"
        )

    hide_elections_from_users_action.short_description = "Hide election(s) from users"  # type: ignore[attr-defined]


@admin.register(Candidate)
class CandidateAdmin(admin.ModelAdmin):
    list_display = ("freeipa_username", "nominated_by", "election")
    list_filter = ("election",)
    search_fields = ("freeipa_username", "nominated_by", "election__name")
    ordering = ("election", "freeipa_username", "id")

    @override
    def get_readonly_fields(self, request: HttpRequest, obj: Candidate | None = None) -> tuple[str, ...]:
        if obj is not None and _is_started(obj.election):
            return ("election", "freeipa_username", "nominated_by")
        return super().get_readonly_fields(request, obj)

    @override
    def has_delete_permission(self, request: HttpRequest, obj: object | None = None) -> bool:
        if isinstance(obj, Candidate) and obj.election.status != Election.Status.draft:
            return False
        return super().has_delete_permission(request, obj)

    @override
    def get_actions(self, request: HttpRequest) -> dict[str, tuple[Callable, str, str]]:
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions


class ExclusionGroupCandidateInline(admin.TabularInline):
    model = ExclusionGroupCandidate
    extra = 0
    autocomplete_fields = ("candidate",)

    # Membership is part of the group's definition, so a started election's is view-only.
    @override
    def has_add_permission(self, request: HttpRequest, obj: ExclusionGroup | None = None) -> bool:
        return not (obj is not None and _is_started(obj.election)) and super().has_add_permission(request, obj)

    @override
    def has_change_permission(self, request: HttpRequest, obj: ExclusionGroup | None = None) -> bool:
        return not (obj is not None and _is_started(obj.election)) and super().has_change_permission(request, obj)

    @override
    def has_delete_permission(self, request: HttpRequest, obj: ExclusionGroup | None = None) -> bool:
        return not (obj is not None and _is_started(obj.election)) and super().has_delete_permission(request, obj)


@admin.register(ExclusionGroup)
class ExclusionGroupAdmin(admin.ModelAdmin):
    list_display = ("name", "election", "max_elected")
    list_filter = ("election",)
    search_fields = ("name", "election__name")
    ordering = ("election", "name", "id")
    inlines = (ExclusionGroupCandidateInline,)

    @override
    def get_readonly_fields(self, request: HttpRequest, obj: ExclusionGroup | None = None) -> tuple[str, ...]:
        if obj is not None and _is_started(obj.election):
            return ("election", "name", "max_elected")
        return super().get_readonly_fields(request, obj)

    @override
    def has_delete_permission(self, request: HttpRequest, obj: ExclusionGroup | None = None) -> bool:
        return not (obj is not None and _is_started(obj.election)) and super().has_delete_permission(request, obj)

    @override
    def get_actions(self, request: HttpRequest) -> dict[str, Any]:
        actions = super().get_actions(request)
        # A bulk delete is a queryset delete: it would skip the started-election check.
        actions.pop("delete_selected", None)
        return actions
