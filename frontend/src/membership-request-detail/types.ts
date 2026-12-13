import type { MembershipRequestDues, MembershipRequestSendMail } from "../membership-requests/types";
import type { MembershipResponse } from "../shared/components/MembershipResponseAnswer.vue";
import { readDatasetBoolean, readDatasetString } from "../shared/dataset";

export interface MembershipRequestDetailBootstrap {
  apiUrl: string;
  backLinkUrl: string;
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
}

export interface MembershipRequestDetailActor {
  show: boolean;
  username: string;
  full_name: string;
  deleted: boolean;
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
    requested_by: MembershipRequestDetailActor;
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
    // A Send Mail handoff to the requester; null without permission to send mail.
    contact: MembershipRequestSendMail | null;
    dues:MembershipRequestDues | null;
    actions: {
      can_request_info: boolean;
      show_on_hold_approve: boolean;
      can_set_dues: boolean;
    };
  };
  self_service?: {
    can_resubmit: boolean;
    can_rescind: boolean;
    committee_email: string;
    user_email: string;
    form: MembershipRequestDetailForm | null;
  };
}

export function readMembershipRequestDetailBootstrap(root: HTMLElement): MembershipRequestDetailBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.membershipRequestDetailApiUrl);
  const backLinkUrl = readDatasetString(root.dataset.membershipRequestDetailBackLinkUrl);
  if (!apiUrl || !backLinkUrl) {
    return null;
  }
  return {
    apiUrl,
    backLinkUrl,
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
  };
}