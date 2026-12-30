import type { MembershipResponse } from "../shared/components/MembershipResponseAnswer.vue";
import { readDatasetBoolean, readDatasetPositiveInt } from "../shared/dataset";
import { formatUsd } from "../shared/membershipPresentation";
import { plural } from "../shared/plural";
import type { UserSummary } from "../shared/types";
import { userLabel } from "../shared/userLabel";
import type { NoteAction } from "./noteActions";

export interface MembershipRequestsBootstrap {
  clearFilterUrl: string;
  pendingApiUrl: string;
  onHoldApiUrl: string;
  pendingPageSize: number;
  onHoldPageSize: number;
  bulkUrl: string;
  approveTemplate: string;
  approveOnHoldTemplate: string;
  rejectTemplate: string;
  requestInfoTemplate: string;
  ignoreTemplate: string;
  sendMailUrl?: string;
  noteAddTemplate: string;
  noteSummaryTemplate: string;
  noteDetailTemplate: string;
  canSetDues: boolean;
}

// User targets carry username and full_name; organization targets carry name and organization_id.
export interface MembershipRequestTarget {
  kind: "user" | "organization";
  username?: string;
  full_name?: string;
  name?: string;
  organization_id?: number | null;
  deleted: boolean;
}

export interface MembershipRequestActor extends UserSummary {
  show: boolean;
  deleted: boolean;
}

export interface MembershipTypeSummary {
  id: string;
  code: string;
  name: string;
  category: string;
}

export interface MembershipRequestRow {
  request_id: number;
  status: "pending" | "on_hold" | string;
  requested_at: string;
  on_hold_since: string | null;
  target: MembershipRequestTarget;
  requested_by: MembershipRequestActor;
  membership_type: MembershipTypeSummary;
  is_renewal: boolean;
  dues: MembershipRequestDues | null;
  // The declared country of residence, when it is embargoed.
  embargoed_country_code?: string | null;
  responses: MembershipResponse[];
}

// Present for organization requests on tiers with dues. current_usd is the in-kind
// waiver a same-tier renewal keeps (null when the sponsor pays the default).
export interface MembershipRequestDues {
  default_usd: number;
  current_usd: number | null;
}

export function isInKindRenewal(dues: MembershipRequestDues | null | undefined): dues is MembershipRequestDues {
  return dues?.current_usd != null;
}

export function inKindDuesSummary(dues: MembershipRequestDues): string {
  return `Pays ${formatUsd(dues.current_usd ?? dues.default_usd)} of ${formatUsd(dues.default_usd)}`;
}

export type MembershipActionKind = "approve" | "approve_on_hold" | "reject" | "rfi" | "ignore";

export interface MembershipRequestActionIntent {
  requestId: number;
  requestStatus: string;
  actionKind: MembershipActionKind;
  actionUrl: string;
  requestTarget: string;
  // The target as a sentence names them, and with the username beside; both default to requestTarget.
  requestTargetName?: string;
  requestTargetLabel?: string;
  membershipType: string;
  // Set when one justification approves several on-hold requests; actionUrl is then the bulk endpoint.
  bulkRequestIds?: number[];
  // Who those are, by request id, to say which ones were skipped.
  bulkRequestNames?: Record<number, string>;
  // An approval must be confirmed for this country.
  embargoedCountryCode?: string | null;
  // Send Mail, where the committee writes a custom email instead of the standard one.
  sendMailUrl?: string;
  // Only for approvers who may set dues.
  dues?: MembershipRequestDues;
}

// What Send Mail needs to open pre-filled; the keys mirror the backend's send_mail_url() arguments.
export interface MembershipRequestSendMail {
  type: string;
  to: string;
  template: string;
  // Template variables, passed to Send Mail as query parameters of their own.
  context: Record<string, string>;
  reply_to: string;
  cc: string[];
  action_status: string;
  // Signed references to files to pre-attach.
  attachments: string[];
}

// An action API's answer to a custom-email action, beyond the shared {ok, error, errors} contract.
export interface MembershipRequestCustomEmailResponse {
  send_mail?: MembershipRequestSendMail;
  // Set instead of send_mail when the action is done but nobody can be emailed.
  warning?: string;
  message?: string;
  // Absent when nothing was decided now (the request already had that status).
  email_queued?: boolean;
}

// The bulk endpoint's answer, the same for every action and queue.
export interface BulkActionResponse {
  approved: number;
  rejected: number;
  ignored: number;
  failures: number;
  group_sync_failures: number;
  // Selected requests that already had the target status.
  already_in_target: number;
  skipped_discounted: number[];
  skipped_embargoed?: number[];
  skipped_country_unknown?: number[];
}

export type BulkAction = "approve" | "reject" | "ignore";

const BULK_ACTION_WORDS: Record<BulkAction, { past: string; done: (result: BulkActionResponse) => number }> = {
  approve: { past: "approved", done: (result) => result.approved },
  reject: { past: "rejected", done: (result) => result.rejected },
  ignore: { past: "ignored", done: (result) => result.ignored },
};

function bulkVerb(action: BulkAction): string {
  const { past } = BULK_ACTION_WORDS[action];
  return `${past[0].toUpperCase()}${past.slice(1)}`;
}

// Says so when every selected request went through cleanly, otherwise "".
export function bulkResultSuccess(action: BulkAction, selectedCount: number, result: BulkActionResponse): string {
  // The server leaves out, without counting it, a request that has since left the queue.
  if (bulkResultWarning(action, selectedCount, result) || BULK_ACTION_WORDS[action].done(result) !== selectedCount) {
    return "";
  }
  return `${bulkVerb(action)} ${selectedCount} ${plural(selectedCount, "request")}.`;
}

// Who an approval left out for the embargo, or because the country could not be read.
function embargoSkips(result: BulkActionResponse, names: Record<number, string>): string {
  const skipped = [
    ...(result.skipped_embargoed ?? []).map((id) => `${names[id] ?? `#${id}`} (embargoed country)`),
    ...(result.skipped_country_unknown ?? []).map((id) => `${names[id] ?? `#${id}`} (country couldn't be read)`),
  ];
  if (!skipped.length) {
    return "";
  }
  const decide = skipped.length === 1 ? "Decide it on its own." : "Decide them on their own.";
  return `${skipped.length} skipped: ${skipped.join(", ")}. ${decide}`;
}

// What went wrong in a bulk action, or "" when nothing did.
export function bulkResultWarning(
  action: BulkAction,
  selectedCount: number,
  result: BulkActionResponse,
  // Who each selected request is for, by id.
  names: Record<number, string> = {},
): string {
  const { past, done } = BULK_ACTION_WORDS[action];
  const problems: string[] = [];
  if (result.failures) {
    problems.push(`${result.failures} failed`);
  }
  if (result.already_in_target) {
    problems.push(`${result.already_in_target} already ${past}`);
  }
  if (result.skipped_discounted.length) {
    const ids = result.skipped_discounted.map((id) => `#${id}`).join(", ");
    problems.push(
      `skipped ${result.skipped_discounted.length} ${plural(result.skipped_discounted.length, "discounted renewal")} (${ids}), to approve individually after confirming the in-kind agreement`,
    );
  }
  if (result.group_sync_failures) {
    problems.push(
      `FreeIPA group access could not be updated for ${result.group_sync_failures} (noted on the ${plural(result.group_sync_failures, "request")})`,
    );
  }
  const skips = embargoSkips(result, names);
  if (problems.length) {
    return [`${bulkVerb(action)} ${done(result)} of ${selectedCount}; ${problems.join("; ")}.`, skips]
      .filter(Boolean)
      .join(" ");
  }
  return skips ? `${done(result)} ${past}. ${skips}` : "";
}

// What the action modal reports once a committee action has gone through.
export interface MembershipActionSuccessEventDetail {
  actionUrl?: string;
  requestStatus?: string;
  actionKind?: string;
  payload?: MembershipRequestCustomEmailResponse | null;
  // A bulk approval's success message.
  bulkSuccess?: string;
  // What was acted on.
  action?: MembershipRequestActionIntent;
}

// What the page says after a decision that leaves the request on screen or takes it off it.
export interface DecisionNotice {
  // Absent for a confirmation that is about no request, such as a dismissed invitation's.
  requestId?: number;
  lead: string;
  rest: string;
}

const DECISION_LEADS: Record<MembershipActionKind, string> = {
  approve: "Approved the",
  approve_on_hold: "Approved the",
  reject: "Rejected the",
  rfi: "Asked for info on the",
  ignore: "Ignored the",
};

export function decisionNotice({ action, payload }: MembershipActionSuccessEventDetail): DecisionNotice | null {
  // A bulk action reports its own counts.
  if (!action || action.bulkRequestIds) {
    return null;
  }
  const { requestId, actionKind, membershipType } = action;
  let rest = "No email goes out.";
  if (actionKind !== "ignore") {
    if (payload?.email_queued === undefined) {
      // Someone else got there first; the server says so.
      return payload?.message ? { requestId, lead: payload.message, rest: "" } : null;
    }
    rest = payload.email_queued ? "An email is on its way." : "No email was sent.";
  }
  const name = action.requestTargetName || action.requestTarget;
  return { requestId, lead: `${DECISION_LEADS[actionKind]} ${membershipType} request from ${name}.`, rest };
}

export function buildSendMailUrl(sendMailUrl: string, sendMail: MembershipRequestSendMail): string {
  const params = new URLSearchParams({
    type: sendMail.type,
    to: sendMail.to,
    template: sendMail.template,
    ...sendMail.context,
  });
  if (sendMail.reply_to) {
    params.set("reply_to", sendMail.reply_to);
  }
  if (sendMail.action_status) {
    params.set("action_status", sendMail.action_status);
  }
  if (sendMail.cc.length) {
    params.set("cc", sendMail.cc.join(", "));
  }
  for (const token of sendMail.attachments) {
    params.append("attachment", token);
  }
  return `${sendMailUrl}?${params.toString()}`;
}

export interface PendingFilterOption {
  value: string;
  count: number;
}

export interface NoteSummary {
  note_count: number;
  approvals: number;
  disapprovals: number;
  current_user_vote: string | null;
}

export interface ContactedEmailLog {
  date: string;
  // A post_office Log status code.
  status: number;
  message: string;
  exception_type: string;
}

export interface ContactedEmail {
  email_id: number;
  to: string[];
  cc: string[];
  bcc: string[];
  subject: string;
  from_email: string;
  reply_to: string;
  // A post_office RecipientDeliveryStatus code, null until the provider reports one.
  recipient_delivery_status: number | null;
  headers: [string, string][];
  html: string;
  text: string;
  logs: ContactedEmailLog[];
}

export interface RequestResubmittedDiffRow {
  question: string;
  old_value: string;
  new_value: string;
}

export interface NoteEntry {
  kind: "message" | "action";
  note_id: number;
  // Messages only.
  rendered_html?: string;
  // Actions only.
  action?: NoteAction;
  contacted_email?: ContactedEmail;
  request_resubmitted_diff_rows?: RequestResubmittedDiffRow[];
}

export interface NoteGroup {
  username: string;
  is_self: boolean;
  // Written by the system (Astra Custodia), not a person.
  is_custos: boolean;
  timestamp: string;
  // Only on a user's or organization's timeline, which spans requests.
  membership_request_id?: number;
  entries: NoteEntry[];
}

export interface NoteDetails {
  groups: NoteGroup[];
  // Lowercased username -> avatar URL, for the authors that have one.
  avatar_urls: Record<string, string>;
}

export function canLinkMembershipRequestTarget(target: MembershipRequestTarget): boolean {
  if (target.kind === "organization" && target.deleted) {
    return false;
  }
  if (target.kind === "user") {
    return Boolean(target.username);
  }
  return Boolean(target.organization_id);
}

export function membershipRequestTargetName(target: MembershipRequestTarget): string {
  if (target.kind === "organization") {
    return target.name || "(unknown organization)";
  }
  return userLabel(target.username || "", target.full_name || "");
}

// The person's name, or the organization's, as a sentence names them.
export function membershipRequestTargetSentenceName(target: MembershipRequestTarget): string {
  return target.kind === "user" ? target.full_name || target.username || "" : membershipRequestTargetName(target);
}

export function requestNames(rows: MembershipRequestRow[]): Record<number, string> {
  return Object.fromEntries(rows.map((row) => [row.request_id, membershipRequestTargetSentenceName(row.target)]));
}

// Identifies the target in action modals: users by username, organizations by name.
export function membershipRequestTargetContext(target: MembershipRequestTarget): string {
  return target.kind === "user" ? target.username || "" : membershipRequestTargetName(target);
}

export function readMembershipRequestsBootstrap(root: HTMLElement): MembershipRequestsBootstrap | null {
  const {
    membershipRequestsClearFilterUrl,
    membershipRequestsPendingApiUrl,
    membershipRequestsOnHoldApiUrl,
    membershipRequestsPendingPageSize,
    membershipRequestsOnHoldPageSize,
    membershipRequestsBulkUrl,
    membershipRequestApproveTemplate,
    membershipRequestApproveOnHoldTemplate,
    membershipRequestRejectTemplate,
    membershipRequestRfiTemplate,
    membershipRequestIgnoreTemplate,
    membershipRequestsSendMailUrl,
    membershipRequestNoteAddTemplate,
    membershipRequestNoteSummaryTemplate,
    membershipRequestNoteDetailTemplate,
    membershipRequestsCanSendMail,
    membershipRequestsCanSetDues,
  } = root.dataset;

  if (
    !membershipRequestsClearFilterUrl
    || !membershipRequestsPendingApiUrl
    || !membershipRequestsOnHoldApiUrl
    || !membershipRequestsBulkUrl
    || !membershipRequestApproveTemplate
    || !membershipRequestApproveOnHoldTemplate
    || !membershipRequestRejectTemplate
    || !membershipRequestRfiTemplate
    || !membershipRequestIgnoreTemplate
    || !membershipRequestNoteAddTemplate
    || !membershipRequestNoteSummaryTemplate
    || !membershipRequestNoteDetailTemplate
  ) {
    return null;
  }

  return {
    clearFilterUrl: membershipRequestsClearFilterUrl,
    pendingApiUrl: membershipRequestsPendingApiUrl,
    onHoldApiUrl: membershipRequestsOnHoldApiUrl,
    pendingPageSize: readDatasetPositiveInt(membershipRequestsPendingPageSize) ?? 25,
    onHoldPageSize: readDatasetPositiveInt(membershipRequestsOnHoldPageSize) ?? 10,
    bulkUrl: membershipRequestsBulkUrl,
    approveTemplate: membershipRequestApproveTemplate,
    approveOnHoldTemplate: membershipRequestApproveOnHoldTemplate,
    rejectTemplate: membershipRequestRejectTemplate,
    requestInfoTemplate: membershipRequestRfiTemplate,
    ignoreTemplate: membershipRequestIgnoreTemplate,
    // Without permission to send mail there is no custom email option, only the standard emails.
    sendMailUrl: readDatasetBoolean(membershipRequestsCanSendMail) ? membershipRequestsSendMailUrl : undefined,
    noteAddTemplate: membershipRequestNoteAddTemplate,
    noteSummaryTemplate: membershipRequestNoteSummaryTemplate,
    noteDetailTemplate: membershipRequestNoteDetailTemplate,
    canSetDues: readDatasetBoolean(membershipRequestsCanSetDues),
  };
}