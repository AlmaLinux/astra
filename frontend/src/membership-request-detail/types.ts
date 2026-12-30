import type { MembershipRequestActor, MembershipRequestDues, MembershipRequestSendMail } from "../membership-requests/types";
import type { MembershipResponse } from "../shared/components/MembershipResponseAnswer.vue";
import { readDatasetBoolean, readDatasetString } from "../shared/dataset";
import type { ReviewCounts } from "../shared/reviewCounts";

export interface MembershipRequestDetailBootstrap {
  apiUrl: string;
  reopenUrl: string;
  noteSummaryUrl: string;
  noteDetailUrl: string;
  noteAddUrl: string;
  notesCanWrite: boolean;
  approveUrl: string;
  approveOnHoldUrl: string;
  rejectUrl: string;
  rfiUrl: string;
  ignoreUrl: string;
  sendMailUrl: string;
  rescindUrl: string;
  resubmitUrl: string;
  writeEmailUrl: string;
}

export interface MembershipRequestDetailTarget {
  show: boolean;
  kind: "user" | "organization";
  // Organization targets carry name; user targets carry full_name.
  name: string;
  full_name: string;
  username: string;
  organization_id: number | null;
  deleted: boolean;
}

export interface MembershipRequestDetailFormField {
  name: string;
  label: string;
  widget: "text" | "textarea";
  value: string;
  required: boolean;
  disabled: boolean;
  help_text: string;
  errors: string[];
}

export interface MembershipRequestDetailForm {
  fields: MembershipRequestDetailFormField[];
  non_field_errors: string[];
}

export interface MembershipRequestDetailPayload {
  viewer: {
    mode: "committee" | "self_service";
  };
  request: {
    id: number;
    status: string;
    requested_at: string | null;
    on_hold_at?: string | null;
    decided_at?: string | null;
    decided_by_username?: string;
    requested_by: MembershipRequestActor;
    requested_for: MembershipRequestDetailTarget;
    membership_type: {
      code?: string;
      name: string;
      category?: string;
    };
    responses: MembershipResponse[];
  };
  committee?: {
    reopen: {
      show: boolean;
    };
    compliance_warning: {
      country_code: string;
      country_label: string;
    } | null;
    // The status of a decision whose custom email nobody has sent yet, else null.
    untold_decision: string | null;
    // The menu's numbers, for those who decide requests.
    review_counts: ReviewCounts | null;
    // A Send Mail handoff to the requester; null without permission to send mail.
    contact: MembershipRequestSendMail | null;
    dues:MembershipRequestDues | null;
    // Null for viewers who may not decide requests.
    actions: {
      can_send_mail: boolean;
      show_on_hold_approve: boolean;
      can_set_dues: boolean;
    } | null;
  };
  self_service?: {
    can_resubmit: boolean;
    can_rescind: boolean;
    committee_email: string;
    // The committee's open question. Empty `text`: it wrote its own email; empty `email`: unknown address.
    question: { asked_at: string; email: string; text: string } | null;
    form: MembershipRequestDetailForm | null;
  };
}

export function readMembershipRequestDetailBootstrap(root: HTMLElement): MembershipRequestDetailBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.membershipRequestDetailApiUrl);
  if (!apiUrl) {
    return null;
  }
  return {
    apiUrl,
    reopenUrl: readDatasetString(root.dataset.membershipRequestDetailReopenUrl),
    noteSummaryUrl: readDatasetString(root.dataset.membershipRequestDetailNoteSummaryUrl),
    noteDetailUrl: readDatasetString(root.dataset.membershipRequestDetailNoteDetailUrl),
    noteAddUrl: readDatasetString(root.dataset.membershipRequestDetailNoteAddUrl),
    notesCanWrite: readDatasetBoolean(root.dataset.membershipRequestDetailNotesCanWrite),
    approveUrl: readDatasetString(root.dataset.membershipRequestDetailApproveUrl),
    approveOnHoldUrl: readDatasetString(root.dataset.membershipRequestDetailApproveOnHoldUrl),
    rejectUrl: readDatasetString(root.dataset.membershipRequestDetailRejectUrl),
    rfiUrl: readDatasetString(root.dataset.membershipRequestDetailRfiUrl),
    ignoreUrl: readDatasetString(root.dataset.membershipRequestDetailIgnoreUrl),
    sendMailUrl: readDatasetString(root.dataset.membershipRequestDetailSendMailUrl),
    rescindUrl: readDatasetString(root.dataset.membershipRequestDetailRescindUrl),
    resubmitUrl: readDatasetString(root.dataset.membershipRequestDetailResubmitUrl),
    writeEmailUrl: readDatasetString(root.dataset.membershipRequestDetailWriteEmailUrl),
  };
}