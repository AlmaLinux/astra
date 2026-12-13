import type { MailProgressResponse } from "../mail-progress/types";
import { readDatasetString } from "../shared/dataset";
import { dateTimeParts, parseDate, partValue, safeTimeZone } from "../shared/dateFormatting";
import type { PaginationPayload } from "../shared/pagination";

export interface ElectionWinnerItem {
  username: string;
  full_name: string;
}

export interface ElectionExclusionGroupCandidate {
  username: string;
  full_name: string;
}

export interface ElectionExclusionGroup {
  name: string;
  max_elected: number;
  candidates: ElectionExclusionGroupCandidate[];
}

export interface ElectionTurnoutStats {
  participating_voter_count: number;
  participating_vote_weight_total: number;
  eligible_voter_count: number;
  eligible_vote_weight_total: number;
  required_participating_voter_count: number;
  required_participating_vote_weight_total: number;
  quorum_met: boolean;
  quorum_percent: number;
  quorum_required: boolean;
  participating_voter_percent: number;
  participating_vote_weight_percent: number;
}

export interface ElectionTurnoutRow {
  day: string;
  count: number;
}

export interface ElectionInfoPayload {
  id: number;
  name: string;
  description: string;
  url: string;
  status: string;
  start_datetime: string;
  end_datetime: string;
  viewer_timezone: string;
  number_of_seats: number;
  quorum: number;
  eligible_group_cn: string;
  can_vote: boolean;
  viewer_email: string | null;
  credential_issued_at: string | null;
  eligibility_min_membership_age_days: number;
  show_turnout_chart: boolean;
  // Null when the viewer may not see turnout yet.
  turnout_stats: ElectionTurnoutStats | null;
  turnout_rows: ElectionTurnoutRow[];
  exclusion_groups: ElectionExclusionGroup[];
  election_is_finished: boolean;
  tally_winners: ElectionWinnerItem[];
  empty_seats: number;
  // Sent to election managers only.
  auto_start_enabled?: boolean;
  auto_end_enabled?: boolean;
  // Null unless an open election's start stopped before emailing every voter or recording itself.
  interrupted_start?: ElectionInterruptedStart | null;
}

export interface ElectionInterruptedStart {
  missing_email_count: number;
  start_recorded: boolean;
}

export interface ElectionInfoResponse {
  election: ElectionInfoPayload;
}

/** Who nominated a candidate: a user (`nominated_by` is the username) or an organization. */
export interface ElectionNominator {
  nominated_by: string;
  nominator_kind: "user" | "organization";
  // The user's full name or the organization's name; blank when unknown.
  nominator_name: string;
}

export interface ElectionCandidateItem extends ElectionNominator {
  id: number;
  username: string;
  full_name: string;
  avatar_url: string;
  description: string;
  url: string;
}

export interface ElectionCandidatesResponse {
  candidates: {
    items: ElectionCandidateItem[];
    pagination: PaginationPayload;
  };
}

export interface EligibleVoterItem {
  username: string;
  full_name: string;
  avatar_url: string;
}

export interface IneligibleVoterDetails {
  reason: string;
  term_start_date: string;
  election_start_date: string;
  days_at_start: number | null;
  days_short: number | null;
}

export interface EligibleVotersResponse {
  eligible_voters: {
    items: EligibleVoterItem[];
    usernames: string[];
    pagination: PaginationPayload;
    // Null once voting has ended: participation can no longer be told apart.
    pending_voter_count: number | null;
  };
}

export interface IneligibleVotersResponse {
  ineligible_voters: {
    items: EligibleVoterItem[];
    details_by_username: Record<string, IneligibleVoterDetails>;
    pagination: PaginationPayload;
  };
}

export interface ElectionStartAutomationBootstrap {
  startApiUrl: string;
  startPreviewApiUrl: string;
  startProgressApiUrl: string;
  autoStartApiUrl: string;
}

/** The management endpoints, given to election managers only; the API's status picks which apply. */
export interface ElectionManageUrls extends ElectionStartAutomationBootstrap {
  extendApiUrl: string;
  concludeApiUrl: string;
  autoEndApiUrl: string;
  tallyApiUrl: string;
  completeStartApiUrl: string;
  reminderProgressApiUrl: string;
  eligibleVotersApiUrl: string;
  ineligibleVotersApiUrl: string;
  sendMailCredentialsApiUrl: string;
  credentialEmailTemplateApiUrl: string;
  credentialEmailPreviewUrl: string;
  // Only for operators who may save email templates (send-mail permission).
  templateSaveUrlTemplate: string | null;
  templateSaveAsUrl: string | null;
}

export interface ElectionDetailBootstrap {
  infoApiUrl: string;
  candidatesApiUrl: string;
  voteUrl: string;
  membershipRequestUrl: string;
  auditLogUrl: string;
  publicBallotsUrl: string;
  publicAuditUrl: string;
  manage: ElectionManageUrls | null;
}

export interface ElectionStartPreview {
  election_name: string;
  number_of_seats: number;
  candidate_count: number;
  eligible_voter_count: number;
}

export interface ElectionStartPreviewResponse {
  ok: boolean;
  start_preview?: ElectionStartPreview | null;
}

export interface ElectionStartResponse extends MailProgressResponse {
  election?: { status: string; auto_start_enabled: boolean };
  /** A refused start lists every unmet requirement as form-wide errors. */
  errors?: { __all__?: string[] };
}

export interface ElectionCredentialResendBootstrap {
  sendMailCredentialsApiUrl: string;
  credentialEmailTemplateApiUrl: string;
  credentialEmailPreviewUrl: string;
  // Only for operators who may save email templates (send-mail permission).
  templateSaveUrlTemplate: string | null;
  templateSaveAsUrl: string | null;
  reminderProgressApiUrl: string;
  electionStatus: string;
  eligibleUsernames: string[];
  pendingVoterCount: number | null;
}

const VIEWER_DATE_TIME_OPTIONS: Intl.DateTimeFormatOptions = {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
};

/**
 * An instant as the viewer sees it in the timezone the API names (the one the server also reads
 * datetime-local input in): "YYYY-MM-DD", "HH:MM" and the zone. Null when unparseable.
 */
export function viewerDateTime(value: string, timezoneName: string): { day: string; time: string; timezone: string } | null {
  const parsed = parseDate(value);
  if (parsed === null) {
    return null;
  }
  let timezone = safeTimeZone(timezoneName);
  let parts: Intl.DateTimeFormatPart[];
  try {
    parts = dateTimeParts(parsed, timezone, VIEWER_DATE_TIME_OPTIONS);
  } catch {
    // An unknown timezone name makes Intl throw.
    timezone = "UTC";
    parts = dateTimeParts(parsed, timezone, VIEWER_DATE_TIME_OPTIONS);
  }
  return {
    day: `${partValue(parts, "year")}-${partValue(parts, "month")}-${partValue(parts, "day")}`,
    time: `${partValue(parts, "hour")}:${partValue(parts, "minute")}`,
    timezone,
  };
}

/** "2026-04-10 12:00 Europe/Paris", or "" when unparseable. */
export function formatElectionDateTime(value: string, timezoneName: string): string {
  const shown = viewerDateTime(value, timezoneName);
  return shown === null ? "" : `${shown.day} ${shown.time} ${shown.timezone}`;
}

function readElectionManageUrls(root: HTMLElement): ElectionManageUrls | null {
  const requiredUrls = {
    extendApiUrl: readDatasetString(root.dataset.electionExtendApiUrl),
    concludeApiUrl: readDatasetString(root.dataset.electionConcludeApiUrl),
    autoEndApiUrl: readDatasetString(root.dataset.electionAutoEndApiUrl),
    tallyApiUrl: readDatasetString(root.dataset.electionTallyApiUrl),
    startApiUrl: readDatasetString(root.dataset.electionStartApiUrl),
    startPreviewApiUrl: readDatasetString(root.dataset.electionStartPreviewApiUrl),
    startProgressApiUrl: readDatasetString(root.dataset.electionStartProgressApiUrl),
    autoStartApiUrl: readDatasetString(root.dataset.electionAutoStartApiUrl),
    completeStartApiUrl: readDatasetString(root.dataset.electionCompleteStartApiUrl),
    reminderProgressApiUrl: readDatasetString(root.dataset.electionReminderProgressApiUrl),
    eligibleVotersApiUrl: readDatasetString(root.dataset.electionEligibleVotersApiUrl),
    ineligibleVotersApiUrl: readDatasetString(root.dataset.electionIneligibleVotersApiUrl),
    sendMailCredentialsApiUrl: readDatasetString(root.dataset.electionSendMailCredentialsApiUrl),
    credentialEmailTemplateApiUrl: readDatasetString(root.dataset.electionCredentialEmailTemplateApiUrl),
    credentialEmailPreviewUrl: readDatasetString(root.dataset.electionEmailRenderPreviewUrl),
  };
  if (!Object.values(requiredUrls).every(Boolean)) {
    return null;
  }
  return {
    ...requiredUrls,
    templateSaveUrlTemplate: readDatasetString(root.dataset.electionTemplateSaveUrlTemplate) || null,
    templateSaveAsUrl: readDatasetString(root.dataset.electionTemplateSaveAsUrl) || null,
  };
}

export function readElectionDetailBootstrap(root: HTMLElement): ElectionDetailBootstrap | null {
  const infoApiUrl = readDatasetString(root.dataset.electionDetailInfoApiUrl);
  const candidatesApiUrl = readDatasetString(root.dataset.electionDetailCandidatesApiUrl);
  const voteUrl = readDatasetString(root.dataset.electionVoteUrl);
  const membershipRequestUrl = readDatasetString(root.dataset.electionMembershipRequestUrl);
  const auditLogUrl = readDatasetString(root.dataset.electionAuditLogUrl);
  const publicBallotsUrl = readDatasetString(root.dataset.electionPublicBallotsUrl);
  const publicAuditUrl = readDatasetString(root.dataset.electionPublicAuditUrl);
  if (
    !infoApiUrl
    || !candidatesApiUrl
    || !voteUrl
    || !membershipRequestUrl
    || !auditLogUrl
    || !publicBallotsUrl
    || !publicAuditUrl
  ) {
    return null;
  }
  return {
    infoApiUrl,
    candidatesApiUrl,
    voteUrl,
    membershipRequestUrl,
    auditLogUrl,
    publicBallotsUrl,
    publicAuditUrl,
    manage: readElectionManageUrls(root),
  };
}
