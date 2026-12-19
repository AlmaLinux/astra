import { readDatasetString } from "../shared/dataset";
import type { PaginationPayload } from "../shared/pagination";
import type { UserSummary } from "../shared/types";

export interface ElectionAuditBootstrap {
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

export interface ElectionAuditBallotEntry {
  timestamp: string | null;
  ballot_hash: string;
  supersedes_ballot_hash: string | null;
}

export interface ElectionAuditItem {
  timestamp: string | null;
  event_type: string;
  payload: Record<string, unknown>;
  ballot_date?: string;
  ballots_count?: number;
  first_timestamp?: string | null;
  last_timestamp?: string | null;
  ballots_preview_truncated?: boolean;
  ballots_preview_limit?: number;
  summary_text?: string;
  audit_text?: string;
  round_rows?: ElectionAuditRoundRow[];
  elected_users?: UserSummary[];
  ballot_entries?: ElectionAuditBallotEntry[];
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
};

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
    quota: number | null;
    empty_seats: number;
    tally_elected_users: UserSummary[];
    sankey_flows: unknown[];
    sankey_elected_nodes: string[];
    sankey_eliminated_nodes: string[];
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

  if (!apiUrl || !summaryApiUrl || !detailUrl || !algorithmUrl || !publicBallotsUrl || !publicAuditUrl || !name) {
    return null;
  }

  return {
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
