import { countryDisplayName } from "../shared/countryName";
import { formatUtcDate } from "../shared/dateFormatting";
import { formatUsd, terminationReasonLabel } from "../shared/membershipPresentation";

// A Note.action as the notes API sends it; which keys are set depends on its type.
export interface NoteAction {
  type: string;
  // vote: approve | disapprove.
  value?: string;
  // contacted: which email went out.
  kind?: string;
  // request_approved: the embargoed country the approval was confirmed for.
  embargoed_country?: string;
  // dues_changed.
  new_dues_usd?: number;
  default_dues_usd?: number;
  discount_percent?: number;
  // expiry_changed.
  old_expires_at?: string | null;
  new_expires_at?: string;
  // terminated | expired.
  expires_at?: string | null;
  reason_category?: string;
  // freeipa_group_add_failed.
  group_cn?: string;
  // representative_changed.
  old?: string;
  new?: string;
}

// type -> [label, Font Awesome Free icon] for the actions with fixed wording.
const ACTION_DISPLAY: Record<string, [string, string]> = {
  request_created: ["Request created", "fa-hand"],
  request_approved: ["Request approved", "fa-circle-check"],
  request_rejected: ["Request rejected", "fa-circle-xmark"],
  request_ignored: ["Request ignored", "fa-ghost"],
  request_reopened: ["Request reopened", "fa-rotate-left"],
  request_on_hold: ["Request on hold", "fa-circle-pause"],
  request_resubmitted: ["Request resubmitted", "fa-rotate-right"],
  request_rescinded: ["Request rescinded", "fa-ban"],
  on_hold_override_approved: ["Request approved (on hold override)", "fa-circle-check"],
  contacted: ["User contacted", "fa-envelope"],
  dues_waiver_review: ["Dues waiver to review", "fa-hand-holding-dollar"],
  representative_changed: ["Representative changed", "fa-user-check"],
};

// Icons of the actions noteActionLabel words from their details.
const WORDED_ACTION_ICONS: Record<string, string> = {
  dues_changed: "fa-hand-holding-dollar",
  expiry_changed: "fa-calendar-days",
  terminated: "fa-user-slash",
  expired: "fa-hourglass-end",
  freeipa_group_add_failed: "fa-triangle-exclamation",
};

const VOTE_DISPLAY: Record<string, [string, string]> = {
  approve: ["Voted approve", "fa-thumbs-up"],
  disapprove: ["Voted disapprove", "fa-thumbs-down"],
};

const CONTACTED_LABELS: Record<string, string> = {
  approved: "Approval email sent",
  accepted: "Approval email sent",
  rejected: "Rejection email sent",
  rfi: "Asked for info",
  on_hold: "Asked for info",
};

function normalized(value: string | undefined): string {
  return String(value || "").trim().toLowerCase();
}

export function noteActionLabel(action: NoteAction): string {
  switch (action.type) {
    case "request_approved":
      if (action.embargoed_country) {
        return `Request approved, embargoed country checked with the committee (${countryDisplayName(action.embargoed_country)})`;
      }
      break;
    case "vote":
      return VOTE_DISPLAY[normalized(action.value)]?.[0] ?? "Voted";
    case "contacted":
      return CONTACTED_LABELS[normalized(action.kind)] ?? "User contacted";
    case "dues_changed": {
      const dues = action.new_dues_usd ?? 0;
      const standard = action.default_dues_usd ?? 0;
      if (dues === standard) {
        return `Dues set to the default ${formatUsd(standard)}`;
      }
      return `Dues set to ${formatUsd(dues)} of ${formatUsd(standard)} (${action.discount_percent}% in-kind discount)`;
    }
    case "expiry_changed": {
      // Expiries are end-of-day UTC, which formatUtcDate keeps.
      const expiresOn = formatUtcDate(action.new_expires_at);
      const previous = formatUtcDate(action.old_expires_at);
      return previous ? `Expiration changed from ${previous} to ${expiresOn}` : `Expiration set to ${expiresOn}`;
    }
    case "freeipa_group_add_failed":
      return `FreeIPA group access could not be granted (${action.group_cn})`;
    case "expired":
      return `Membership expired on ${formatUtcDate(action.expires_at)}`;
    case "terminated": {
      if (action.reason_category) {
        return `Membership terminated by member (${terminationReasonLabel(action.reason_category)})`;
      }
      const expiresOn = formatUtcDate(action.expires_at);
      return expiresOn ? `Membership terminated (was due to expire ${expiresOn})` : "Membership terminated";
    }
  }
  return ACTION_DISPLAY[action.type]?.[0] ?? (action.type || "Action");
}

export function noteActionIcon(action: NoteAction): string {
  if (action.type === "vote") {
    return VOTE_DISPLAY[normalized(action.value)]?.[1] ?? "fa-thumbs-up";
  }
  return WORDED_ACTION_ICONS[action.type] ?? ACTION_DISPLAY[action.type]?.[1] ?? "fa-bolt";
}

// Pastel author colours: dark text (the bubble CSS default) reads well on every one of them.
const BUBBLE_BACKGROUNDS = [
  "#BBDEFB", "#C8E6C9", "#FFE0B2", "#E1BEE7", "#B2EBF2", "#FFF9C4", "#F8BBD0", "#D1C4E9", "#C5CAE9", "#DCEDC8",
  "#F0F4C3", "#B2DFDB", "#FFECB3", "#FFCCBC", "#D7CCC8", "#CFD8DC", "#B3E5FC", "#C5E1A5", "#FFCDD2", "#E6EE9C",
];
// Neutral bubbles follow the theme through Bootstrap's variables. System messages are one step
// darker than the action grey, so they stand apart from people's.
const CUSTOS_BUBBLE_BACKGROUND = "var(--bs-secondary-bg)";
export const ACTION_BUBBLE_BACKGROUND = "var(--bs-tertiary-bg)";

/** The message bubble background of another author: a stable colour per username. */
export function noteBubbleBackground(username: string, isCustos: boolean): string {
  if (isCustos) {
    return CUSTOS_BUBBLE_BACKGROUND;
  }
  // FNV-1a: any stable hash will do, as long as an author keeps one colour across page loads.
  let hash = 0x811c9dc5;
  for (const char of username.trim().toLowerCase()) {
    hash = Math.imul(hash ^ (char.codePointAt(0) ?? 0), 0x01000193) >>> 0;
  }
  return BUBBLE_BACKGROUNDS[hash % BUBBLE_BACKGROUNDS.length] ?? CUSTOS_BUBBLE_BACKGROUND;
}
