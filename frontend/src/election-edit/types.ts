import type { ElectionNominator } from "../election-detail/types";
import type { ComposeTemplateOption, ComposeVariable } from "../email-tools/types";
import { formatDateInputValue, shiftIsoDay } from "../shared/dateFormatting";

export interface ElectionEditBootstrap {
  apiUrl: string;
  saveApiUrl: string;
  deleteApiUrl: string | null;
  eligibleUsersSearchApiUrl: string;
  nominationUsersSearchApiUrl: string;
  groupsSearchApiUrl: string;
  emailTemplateApiUrl: string;
  emailPreviewApiUrl: string;
  // Only for operators who may save email templates (send-mail permission).
  templateSaveUrlTemplate: string | null;
  templateSaveAsUrl: string | null;
  startApiUrl: string | null;
  startPreviewApiUrl: string | null;
  startProgressApiUrl: string | null;
  autoStartApiUrl: string | null;
  editUrlTemplate: string;
  electionsUrl: string;
}

export interface ElectionEditElection {
  id: number | null;
  name: string;
  description: string;
  url: string;
  start_datetime: string | null;
  end_datetime: string | null;
  number_of_seats: number;
  quorum: number;
  eligible_group_cn: string;
  auto_start_enabled: boolean;
}

export interface ElectionEditCandidate extends ElectionNominator {
  id: number;
  freeipa_username: string;
  full_name: string;
  description: string;
  url: string;
}

export interface ElectionEditExclusionGroup {
  id: number;
  name: string;
  max_elected: number;
  candidate_usernames: string[];
}

export interface ElectionEditPayload {
  ok: boolean;
  election: ElectionEditElection;
  candidates: ElectionEditCandidate[];
  exclusion_groups: ElectionEditExclusionGroup[];
  min_membership_age_days: number;
  // What keeps the saved draft from starting, by field.
  problems: FieldErrors;
}

export interface CredentialEmailTemplatePayload {
  subject: string;
  html_content: string;
  text_content: string;
  variables: ComposeVariable[];
  template_options: ComposeTemplateOption[];
  selected_template_id: number | null;
}

export type FieldErrors = Record<string, string[]>;

export interface ElectionSaveRejection {
  errors?: FieldErrors;
  candidate_errors?: FieldErrors[];
  group_errors?: FieldErrors[];
}

export interface OrganizationSearchResult {
  id: string;
  name: string;
}

function optionalUrl(value: string | undefined): string | null {
  return String(value || "").trim() || null;
}

export function readElectionEditBootstrap(root: HTMLElement): ElectionEditBootstrap | null {
  const data = root.dataset;
  const apiUrl = String(data.electionEditApiUrl || "").trim();
  const saveApiUrl = String(data.electionEditSaveApiUrl || "").trim();
  if (!apiUrl || !saveApiUrl) {
    return null;
  }
  return {
    apiUrl,
    saveApiUrl,
    deleteApiUrl: optionalUrl(data.electionEditDeleteApiUrl),
    eligibleUsersSearchApiUrl: String(data.electionEditEligibleUsersSearchApiUrl || ""),
    nominationUsersSearchApiUrl: String(data.electionEditNominationUsersSearchApiUrl || ""),
    groupsSearchApiUrl: String(data.electionEditGroupsSearchApiUrl || ""),
    emailTemplateApiUrl: String(data.electionEditEmailTemplateApiUrl || ""),
    emailPreviewApiUrl: String(data.electionEditEmailPreviewApiUrl || ""),
    templateSaveUrlTemplate: optionalUrl(data.electionEditTemplateSaveUrlTemplate),
    templateSaveAsUrl: optionalUrl(data.electionEditTemplateSaveAsUrl),
    startApiUrl: optionalUrl(data.electionEditStartApiUrl),
    startPreviewApiUrl: optionalUrl(data.electionEditStartPreviewApiUrl),
    startProgressApiUrl: optionalUrl(data.electionEditStartProgressApiUrl),
    autoStartApiUrl: optionalUrl(data.electionEditAutoStartApiUrl),
    editUrlTemplate: String(data.electionEditUrlTemplate || ""),
    electionsUrl: String(data.electionEditElectionsUrl || ""),
  };
}

export function organizationLabel(name: string): string {
  return `${name} (organization)`;
}

/** The `YYYY-MM-DDTHH:MM` a datetime-local input shows for a server ISO datetime (server's timezone). */
export function datetimeLocalValue(iso: string | null): string {
  return iso ? iso.slice(0, 16) : "";
}

/** The UTC ISO day of an election start value; "" when it is empty or unparseable. */
function utcDayFromStartValue(startValue: string): string {
  const raw = String(startValue || "").trim();
  // A datetime-local value has no offset; the server reads it as a UTC wall-clock time.
  const hasExplicitOffset = /(?:Z|[+-]\d{2}:?\d{2})$/.test(raw);
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(raw) && !hasExplicitOffset) {
    return raw.slice(0, 10);
  }
  return formatDateInputValue(raw || null);
}

/** The first day memberships must predate to count for an election starting at startValue. */
export function eligibilityCutoffDate(startValue: string, minAgeDays: number): string | null {
  return shiftIsoDay(utcDayFromStartValue(startValue), -minAgeDays) || null;
}
