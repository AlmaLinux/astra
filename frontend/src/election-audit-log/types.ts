import { readDatasetPositiveInt, readDatasetString } from "../shared/dataset";
import {
  readVerificationScriptUrls,
  type VerificationCandidate,
  type VerificationScriptUrls,
} from "../shared/electionVerification";
import type { PaginationPayload } from "../shared/pagination";
import type { UserSummary } from "../shared/types";

export interface ElectionAuditBootstrap extends VerificationScriptUrls {
  electionId: number;
  apiUrl: string;
  summaryApiUrl: string;
  detailUrl: string;
  algorithmUrl: string;
  publicBallotsUrl: string;
  publicAuditUrl: string;
  name: string;
  status: string;
  startDatetime: string;
  endDatetime: string;
  numberOfSeats: number;
  algorithmName: string;
  algorithmVersion: string;
}

export interface ElectionAuditRoundRow {
  candidate_id: number;
  // "" when the candidate no longer exists.
  candidate_username: string;
  retained_total: string;
  retention_factor: string;
  is_elected: boolean;
  is_eliminated: boolean;
}

export interface ElectionAuditRekor {
  is_recorded: boolean;
  log_id?: string;
  endpoint?: string | null;
  log_index?: number | null;
  integrated_time?: string | null;
}

export interface ElectionAuditItem {
  timestamp: string | null;
  event_type: string;
  payload: Record<string, unknown>;
  ballot_date?: string;
  ballots_count?: number;
  summary_text?: string;
  audit_text?: string;
  round_rows?: ElectionAuditRoundRow[];
  elected_users?: UserSummary[];
  // Present for the event types that are attested to Rekor.
  rekor?: ElectionAuditRekor;
}

export interface ElectionAuditLogResponse {
  audit_log: {
    items: ElectionAuditItem[];
    pagination: PaginationPayload;
  };
}

const EVENT_PRESENTATION: Record<string, { title: string; icon: string }> = {
  election_started: { title: "Election started", icon: "fas fa-play text-bg-success" },
  ballot_submitted: { title: "Ballot submitted", icon: "fas fa-vote-yea text-bg-primary" },
  ballots_submitted_summary: { title: "Ballots submitted", icon: "fas fa-layer-group text-bg-primary" },
  quorum_reached: { title: "Quorum reached", icon: "fas fa-check-circle text-bg-success" },
  election_end_extended: { title: "Election end extended", icon: "fas fa-calendar-plus text-bg-warning" },
  chain_head_checkpoint: { title: "Ballot chain checkpoint", icon: "fas fa-link text-bg-info" },
  election_closed: { title: "Election closed", icon: "fas fa-lock text-bg-warning" },
  election_anonymized: { title: "Election anonymized", icon: "fas fa-user-secret text-bg-dark" },
  tally_round: { title: "Tally round", icon: "fas fa-calculator text-bg-info" },
  tally_completed: { title: "Tally completed", icon: "fas fa-flag-checkered text-bg-success" },
  rekor_attestation_disabled: { title: "Not recorded in the public log", icon: "fas fa-unlink text-bg-warning" },
  rekor_attestation_failed: { title: "Public log attempt failed", icon: "fas fa-exclamation-triangle text-bg-warning" },
  election_credentials_delivered: { title: "Credential emails delivered", icon: "fas fa-envelope text-bg-secondary" },
  election_auto_start_failed: { title: "Automatic start refused", icon: "fas fa-exclamation-triangle text-bg-danger" },
  election_auto_end_deferred_quorum: {
    title: "Automatic end deferred: quorum not met",
    icon: "fas fa-hourglass-half text-bg-warning",
  },
  election_close_failed: { title: "Close failed", icon: "fas fa-exclamation-triangle text-bg-danger" },
  tally_failed: { title: "Tally failed", icon: "fas fa-exclamation-triangle text-bg-danger" },
  election_hidden: { title: "Election hidden from users", icon: "fas fa-eye-slash text-bg-dark" },
};

// One-line explanations of the events that carry no data of their own, or whose data is a few counts.
const REKOR_NOTE_ENTRY = "Download the audit log (JSON) to see which entries are recorded.";

/** The sentence a simple event shows in the timeline, or "" when the event has a body of its own. */
export function auditEventBody(item: ElectionAuditItem): string {
  const payload = item.payload;
  switch (item.event_type) {
    case "rekor_attestation_disabled":
      return "Recording to the public transparency log (Rekor) was not configured when this election started. Its audit log and ballots can be checked against each other, but not against an independent record.";
    case "rekor_attestation_failed":
      return `An attempt to record an entry in the public transparency log (Rekor) failed. Astra retries every hour. ${REKOR_NOTE_ENTRY}`;
    case "election_credentials_delivered":
      return `${payload.eligible_voters} eligible voters, ${payload.emailed} emailed, ${payload.skipped} skipped, ${payload.failures} failed.`;
    case "election_auto_start_failed":
      return String(payload.reason ?? "");
    case "election_auto_end_deferred_quorum":
      return `The scheduled end passed, but the quorum of ${payload.quorum_percent}% was not met, so voting stays open.`;
    case "election_close_failed":
    case "tally_failed":
      return String(payload.error ?? "");
    default:
      return "";
  }
}

/** The Rekor entry's address, or "" when the export does not say which log or entry. */
export function rekorEntryUrl(rekor: ElectionAuditRekor): string {
  return rekor.endpoint && rekor.log_id ? `${rekor.endpoint}/api/v1/log/entries/${rekor.log_id}` : "";
}

export function auditEventIcon(item: ElectionAuditItem): string {
  return EVENT_PRESENTATION[item.event_type]?.icon ?? "fas fa-info-circle text-bg-secondary";
}

export function auditEventTitle(item: ElectionAuditItem): string {
  if (item.event_type === "tally_round") {
    const round = item.payload.round;
    const iteration = item.payload.iteration;
    if (typeof round === "number" && typeof iteration === "number" && round !== iteration) {
      return `Tally round ${round} (iteration ${iteration})`;
    }
    if (typeof round === "number") {
      return `Tally round ${round}`;
    }
    if (typeof iteration === "number") {
      return `Tally iteration ${iteration}`;
    }
  }
  return EVENT_PRESENTATION[item.event_type]?.title ?? item.event_type.replaceAll("_", " ");
}

// Event types the timeline offers a "jump to" link for, in display order of their labels.
const JUMP_TARGETS: Record<string, { anchor: string; label: string }> = {
  election_closed: { anchor: "jump-election-closed", label: "Election closed" },
  tally_round: { anchor: "jump-tally-rounds", label: "Tally rounds" },
  tally_completed: { anchor: "jump-tally-completed", label: "Results" },
};

export interface AuditJumpLink {
  anchor: string;
  label: string;
  item: ElectionAuditItem;
}

/** One jump link per jumpable event type on the page, pointing at its first (newest) item. */
export function auditJumpLinks(items: ElectionAuditItem[]): AuditJumpLink[] {
  const links: AuditJumpLink[] = [];
  for (const item of items) {
    const target = JUMP_TARGETS[item.event_type];
    if (target && !links.some((link) => link.anchor === target.anchor)) {
      links.push({ ...target, item });
    }
  }
  return links;
}

export interface ElectionAuditSummaryResponse {
  summary: {
    ballots_cast: number;
    votes_cast: number;
    // The stored result's quota, a decimal string in every algorithm version.
    quota: string | null;
    empty_seats: number;
    tally_elected_users: UserSummary[];
    sankey_flows: unknown[];
    sankey_elected_nodes: string[];
    sankey_eliminated_nodes: string[];
    // Sorted by username.
    candidates: VerificationCandidate[];
  };
}

export function readElectionAuditBootstrap(root: HTMLElement): ElectionAuditBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.electionAuditLogApiUrl);
  const summaryApiUrl = readDatasetString(root.dataset.electionAuditSummaryApiUrl);
  const detailUrl = readDatasetString(root.dataset.electionAuditDetailUrl);
  const algorithmUrl = readDatasetString(root.dataset.electionAuditAlgorithmUrl);
  const publicBallotsUrl = readDatasetString(root.dataset.electionAuditPublicBallotsUrl);
  const publicAuditUrl = readDatasetString(root.dataset.electionAuditPublicAuditUrl);
  const name = readDatasetString(root.dataset.electionAuditElectionName);
  const status = readDatasetString(root.dataset.electionAuditElectionStatus);
  const startDatetime = readDatasetString(root.dataset.electionAuditStartDatetime);
  const endDatetime = readDatasetString(root.dataset.electionAuditEndDatetime);
  const algorithmName = readDatasetString(root.dataset.electionAuditAlgorithmName);
  const algorithmVersion = readDatasetString(root.dataset.electionAuditAlgorithmVersion);
  const numberOfSeats = Number.parseInt(String(root.dataset.electionAuditNumberOfSeats || "0"), 10);
  const electionId = readDatasetPositiveInt(root.dataset.electionAuditElectionId);
  const scriptUrls = readVerificationScriptUrls(root);

  if (
    !apiUrl
    || !summaryApiUrl
    || !detailUrl
    || !algorithmUrl
    || !publicBallotsUrl
    || !publicAuditUrl
    || !name
    || electionId === null
    || !scriptUrls
  ) {
    return null;
  }

  return {
    ...scriptUrls,
    electionId,
    apiUrl,
    summaryApiUrl,
    detailUrl,
    algorithmUrl,
    publicBallotsUrl,
    publicAuditUrl,
    name,
    status,
    startDatetime,
    endDatetime,
    numberOfSeats: Number.isNaN(numberOfSeats) ? 0 : numberOfSeats,
    algorithmName,
    algorithmVersion,
  };
}
