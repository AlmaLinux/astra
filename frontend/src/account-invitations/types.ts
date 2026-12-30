/**
 * Types and bootstrap readers for the account invitations pages.
 */

import { readDatasetPositiveInt, readDatasetString } from "../shared/dataset";

export interface AccountInvitationRow {
  invitation_id: number;
  email: string;
  full_name: string;
  note: string;
  invited_by_username: string;
  invited_at: string | null;
  send_count: number;
  last_sent_at: string | null;
  status: "pending" | "accepted";
  // Accepted-specific
  accepted_at?: string;
  accepted_username?: string;
  freeipa_matched_usernames?: readonly string[];
  // Organization info if linked
  organization_id?: number;
  organization_name?: string;
}

export interface AccountInvitationsBootstrap {
  // API URLs; resend and dismiss carry __invitation_id__ in place of the invitation id.
  pendingApiUrl: string;
  acceptedApiUrl: string;
  refreshApiUrl: string;
  resendApiUrl: string;
  dismissApiUrl: string;
  bulkApiUrl: string;
  mailProgressApiUrl: string;
  pageSize: number;
}

export function readAccountInvitationsBootstrap(root: HTMLElement): AccountInvitationsBootstrap | null {
  const bootstrap = {
    pendingApiUrl: readDatasetString(root.dataset.accountInvitationsPendingApiUrl),
    acceptedApiUrl: readDatasetString(root.dataset.accountInvitationsAcceptedApiUrl),
    refreshApiUrl: readDatasetString(root.dataset.accountInvitationsRefreshApiUrl),
    resendApiUrl: readDatasetString(root.dataset.accountInvitationsResendApiUrl),
    dismissApiUrl: readDatasetString(root.dataset.accountInvitationsDismissApiUrl),
    bulkApiUrl: readDatasetString(root.dataset.accountInvitationsBulkApiUrl),
    mailProgressApiUrl: readDatasetString(root.dataset.accountInvitationsMailProgressApiUrl),
  };
  const pageSize = readDatasetPositiveInt(root.dataset.accountInvitationsPageSize);
  if (pageSize === null || Object.values(bootstrap).some((value) => !value)) {
    return null;
  }
  return { ...bootstrap, pageSize };
}

export interface AccountInvitationsUploadBootstrap {
  uploadApiUrl: string;
  sendApiUrl: string;
}

export function readAccountInvitationsUploadBootstrap(root: HTMLElement): AccountInvitationsUploadBootstrap | null {
  const uploadApiUrl = readDatasetString(root.dataset.uploadApiUrl);
  const sendApiUrl = readDatasetString(root.dataset.sendApiUrl);
  if (!uploadApiUrl || !sendApiUrl) {
    return null;
  }
  return { uploadApiUrl, sendApiUrl };
}

export type InvitationPreviewStatus = "new" | "resend" | "existing" | "invalid" | "duplicate";

export interface InvitationPreviewRow {
  email: string;
  full_name: string;
  note: string;
  status: InvitationPreviewStatus;
  /** Why a row is invalid, duplicate or existing; empty for new and resend rows. */
  reason: "" | "missing_email" | "invalid_email" | "too_long" | "duplicate_email" | "has_account" | "accepted_invitation";
  freeipa_usernames: string[];
}

export interface InvitationPreview {
  rows: InvitationPreviewRow[];
  counts: Record<InvitationPreviewStatus, number>;
  email_templates: Array<{ name: string; description: string }>;
}

/** The upload was refused: the file has headings, and none is the email column. */
export interface InvitationMissingColumn {
  found: string[];
  required: string[];
  optional: string[];
}

/** What the send step did with each previewed row. */
export interface InvitationSendSummary {
  queued: number;
  existing: number;
  invalid: number;
  duplicate: number;
  skipped_org_linked: number;
  config_error: number;
  failed: number;
}
