const MEMBERSHIP_TIER_CLASSES: Record<string, string> = {
  platinum: "membership-platinum",
  gold: "membership-gold",
  silver: "membership-silver",
  ruby: "membership-ruby",
};

// The words for a request's state, for the committee and for whoever the request is for.
const COMMITTEE_STATUS_LABELS: Record<string, string> = {
  pending: "Pending",
  on_hold: "On hold",
  approved: "Approved",
  rejected: "Rejected",
  ignored: "Ignored",
  rescinded: "Rescinded",
};

// The member reads plainer words. "ignored" has none of its own.
const MEMBER_STATUS_LABELS: Record<string, string> = {
  ...COMMITTEE_STATUS_LABELS,
  pending: "Under review",
  on_hold: "Action required",
  rescinded: "Withdrawn",
};

export function committeeRequestStatusLabel(status: string): string {
  return COMMITTEE_STATUS_LABELS[status] ?? status.replace(/_/g, " ");
}

export function memberRequestStatusLabel(status: string): string {
  return MEMBER_STATUS_LABELS[status] ?? status.replace(/_/g, " ");
}

// One label per MembershipLog.Action; those that leave a request in a state share its word.
const MEMBERSHIP_LOG_ACTION_LABELS: Record<string, string> = {
  ...COMMITTEE_STATUS_LABELS,
  requested: "Requested",
  resubmitted: "Resubmitted",
  reopened: "Reopened",
  representative_changed: "Representative changed",
  expiry_changed: "Expiry changed",
  dues_changed: "Dues changed",
  terminated: "Terminated",
  expired: "Expired",
  invoice_generated: "Invoice generated",
  invoice_regenerated: "Invoice regenerated",
};

// A log entry about a request is an event, so it reads as one. Without a request (a membership added
// by hand or imported) there was no such event, and the words above stay.
const COMMITTEE_EVENT_LABELS: Record<string, string> = {
  requested: "Request sent",
  on_hold: "Information requested",
  resubmitted: "Information sent",
  approved: "Request approved",
  rejected: "Request rejected",
  ignored: "Request ignored",
  reopened: "Request reopened",
  rescinded: "Request withdrawn",
};

const MEMBER_EVENT_LABELS: Record<string, string> = {
  ...COMMITTEE_EVENT_LABELS,
  on_hold: "We asked you a question",
  resubmitted: "You answered",
};

export function membershipLogActionLabel(action: string, hasRequest: boolean): string {
  const normalized = String(action || "").trim().toLowerCase();
  return (hasRequest ? COMMITTEE_EVENT_LABELS[normalized] : undefined)
    ?? MEMBERSHIP_LOG_ACTION_LABELS[normalized]
    ?? normalized.replace(/_/g, " ");
}

export function memberLogActionLabel(action: string, hasRequest: boolean): string {
  return (hasRequest ? MEMBER_EVENT_LABELS[action] : undefined)
    ?? MEMBER_STATUS_LABELS[action]
    ?? membershipLogActionLabel(action, hasRequest);
}

// Mirrors MembershipTerminationFeedback.ReasonCategory.
const TERMINATION_REASON_LABELS: Record<string, string> = {
  privacy: "Privacy",
  no_longer_needed: "No longer needed",
  duplicate: "Duplicate membership",
  other: "Other",
};

export function terminationReasonLabel(category: string): string {
  return TERMINATION_REASON_LABELS[category] || category;
}

export function formatUsd(amount: number): string {
  return `$${amount.toLocaleString("en-US")}`;
}

// Committee-entered dues ("" for the standard price) may only discount, never surcharge.
export function duesAmountError(amount: string, defaultUsd: number): string {
  return amount !== "" && Number(amount) > defaultUsd ? `The annual dues can't exceed the standard price of ${formatUsd(defaultUsd)}.` : "";
}

export function membershipTypeDescription(membershipType: { description: string; annual_dues_usd: number }): string {
  const { description, annual_dues_usd } = membershipType;
  if (!(annual_dues_usd > 0)) {
    return description;
  }

  const dues = `Annual dues: ${formatUsd(annual_dues_usd)} USD`;
  return description ? `${description} (${dues})` : dues;
}

// The badge classes of a held membership, coloured by tier.
export function membershipTierClass(code: string): string {
  const tierClass = MEMBERSHIP_TIER_CLASSES[String(code || "").trim().toLowerCase()] || "membership-standard";
  return `badge alx-status-badge ${tierClass} alx-status-badge--active`;
}

// The membership request form, with the tier pre-selected.
export function membershipRequestActionUrl(membershipRequestUrl: string, membershipTypeCode: string): string {
  return `${membershipRequestUrl}?${new URLSearchParams({ membership_type: membershipTypeCode })}`;
}

export function pendingMembershipBadge(status: string, isOwner: boolean): { label: string; className: string } {
  const normalizedStatus = String(status || "").trim().toLowerCase();
  const isOnHold = normalizedStatus === "on_hold";
  // Anyone but the owner who is shown a waiting request is on the committee.
  const label = isOwner ? memberRequestStatusLabel(normalizedStatus) : committeeRequestStatusLabel(normalizedStatus);
  const statusClass = isOnHold ? "alx-status-badge--action" : "alx-status-badge--review";
  const legacyClass = isOnHold ? "membership-action-required" : "membership-under-review";

  return {
    label,
    className: `badge ${legacyClass} alx-status-badge ${statusClass}`,
  };
}