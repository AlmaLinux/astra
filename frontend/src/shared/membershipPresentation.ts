const MEMBERSHIP_TIER_CLASSES: Record<string, string> = {
  platinum: "membership-platinum",
  gold: "membership-gold",
  silver: "membership-silver",
  ruby: "membership-ruby",
};

// One label per MembershipLog.Action.
const MEMBERSHIP_LOG_ACTION_LABELS: Record<string, string> = {
  requested: "Requested",
  on_hold: "On Hold",
  resubmitted: "Resubmitted",
  approved: "Approved",
  rejected: "Rejected",
  ignored: "Ignored",
  reopened: "Reopened",
  rescinded: "Rescinded",
  representative_changed: "Representative changed",
  expiry_changed: "Expiry changed",
  dues_changed: "Dues changed",
  terminated: "Terminated",
  expired: "Expired",
  invoice_generated: "Invoice generated",
  invoice_regenerated: "Invoice regenerated",
};

export function membershipLogActionLabel(action: string): string {
  const normalized = String(action || "").trim().toLowerCase();
  return MEMBERSHIP_LOG_ACTION_LABELS[normalized] || normalized.replace(/_/g, " ");
}

// The member's own pages avoid "rescind": they withdraw a request.
export function memberLogActionLabel(action: string): string {
  return action === "rescinded" ? "Withdrawn" : membershipLogActionLabel(action);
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
  const label = isOnHold ? (isOwner ? "Action required" : "On hold") : "Under review";
  const statusClass = isOnHold ? "alx-status-badge--action" : "alx-status-badge--review";
  const legacyClass = isOnHold ? "membership-action-required" : "membership-under-review";

  return {
    label,
    className: `badge ${legacyClass} alx-status-badge ${statusClass}`,
  };
}