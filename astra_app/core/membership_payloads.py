"""Canonical wire shapes for the membership panel.

The user profile and the organization detail page render the same membership
panel: an active-membership list with renewal / tier-change / expiry-management
actions, plus a pending-request list. Both used to serialize those entries
independently, which is how the organization page silently shipped without a
renewal CTA for months -- the concept existed twice under different key names,
so nothing flagged the missing flag.

Both surfaces now build their entries here, and
``tests/test_membership_payload_contract.py`` locks the two payloads to
``MEMBERSHIP_ENTRY_CAPABILITY_KEYS`` so a capability added to one surface
cannot silently skip the other.
"""

from collections.abc import Iterable
from typing import Final

from core.membership import MembershipPanelEntry
from core.models import Membership, MembershipRequest, MembershipType
from core.views_utils import url_template

# Every capability flag a membership entry exposes. Both surfaces must emit all
# of these; the contract test fails if one drifts.
MEMBERSHIP_ENTRY_CAPABILITY_KEYS: Final[frozenset[str]] = frozenset({
    "can_renew",
    "can_request_tier_change",
    "can_manage",
})


def membership_action_url_templates() -> dict[str, str]:
    """The committee's manage-membership endpoints, with ``__membership_id__`` for an entry's ``id``."""
    return {
        "membership_update_url_template": url_template("api-membership-update", membership_id="membership_id"),
        "membership_terminate_url_template": url_template("api-membership-terminate", membership_id="membership_id"),
    }


def serialize_membership_type(membership_type: MembershipType) -> dict[str, object]:
    return {
        "name": membership_type.name,
        "code": membership_type.code,
        "description": membership_type.description,
        "annual_dues_usd": membership_type.annual_dues_usd,
    }


def serialize_membership_entry(
    entry: MembershipPanelEntry,
    *,
    can_act: bool,
    can_view: bool,
    can_manage: bool,
    invoice: dict[str, str | None] | None,
    dues_usd: int | None,
) -> dict[str, object]:
    """Serialize one active membership for the shared membership panel.

    ``can_act`` is the "may initiate requests for this target" gate: the profile
    owner on the user profile, the representative or an ``ASTRA_ADD_MEMBERSHIP``
    holder on an organization. It gates both request-driven CTAs so a read-only
    reviewer never sees an action they cannot take.

    ``invoice`` is the sponsorship invoice ({number, url}) the viewer may
    (re)generate, if any; individual memberships never have one.

    ``dues_usd`` is what a sponsor pays per year after any in-kind discount;
    None for individual memberships.
    """

    membership = entry.membership
    code = membership.membership_type.code
    can_renew = can_act and entry.is_expiring_soon and not entry.has_pending_request_in_category
    can_change_tier = can_act and entry.can_request_tier_change

    return {
        "kind": "membership",
        "key": f"membership-{code}",
        # Identifies the membership to the committee's manage-membership endpoints.
        "id": membership.pk,
        "request_id": entry.request_id if can_act or can_view else None,
        "membership_type": serialize_membership_type(membership.membership_type),
        "created_at": membership.created_at.isoformat(),
        "expires_at": membership.expires_at.isoformat(),
        "is_expiring_soon": entry.is_expiring_soon,
        "can_renew": can_renew,
        # Renewal always re-requests the tier already held.
        "renewal_membership_type_code": code if can_renew else "",
        "can_request_tier_change": can_change_tier,
        "tier_change_membership_type_code": entry.tier_change_membership_type_code if can_change_tier else "",
        "can_manage": can_manage,
        "invoice": invoice,
        "dues_usd": dues_usd,
    }


def serialize_pending_membership_entry(
    membership_request: MembershipRequest,
    *,
    organization_name: str = "",
) -> dict[str, object]:
    """Serialize one pending membership request for the shared membership panel."""

    return {
        "kind": "pending",
        "key": f"pending-{membership_request.pk}",
        "membership_type": serialize_membership_type(membership_request.membership_type),
        "request_id": membership_request.pk,
        "status": membership_request.status,
        "organization_name": organization_name,
    }


def membership_replaced_by(membership_request: MembershipRequest, held: Iterable[Membership]) -> Membership | None:
    """The held membership the request would renew or change: the one in its category."""
    category_id = membership_request.membership_type.category_id
    return next((membership for membership in held if membership.membership_type.category_id == category_id), None)


def serialize_organization_pending_entry(
    membership_request: MembershipRequest,
    *,
    replaced: Membership | None,
    dues: dict[str, int | None] | None,
    organization_name: str = "",
) -> dict[str, object]:
    """An organization's pending request, with what keeps it from reading as a second membership."""

    return {
        **serialize_pending_membership_entry(membership_request, organization_name=organization_name),
        "replaces_membership_type_code": replaced.membership_type_id if replaced else None,
        "dues": dues,
    }
