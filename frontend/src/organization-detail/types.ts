import type { MembershipEntryData } from "../shared/components/MembershipEntryItem.vue";
import type { MembershipReplacingEntry } from "../shared/components/MembershipReplacingRequest.vue";
import { readDatasetBoolean, readDatasetString } from "../shared/dataset";
import type { UserSummary } from "../shared/types";

// Present only when the viewer may (re)generate it; available is false until a PDF is stored.
// organization_id is null in the audit log once the organization is deleted.
export interface OrganizationDetailInvoice {
  number: string;
  organization_id: number | null;
  available: boolean;
}

export interface OrganizationDetailMembership extends MembershipEntryData {
  invoice: OrganizationDetailInvoice | null;
  // What the sponsor pays per year after any in-kind discount.
  dues_usd: number | null;
}

export interface OrganizationDetailContactGroup {
  key: string;
  name: string;
  email: string;
  phone: string;
}

export interface OrganizationDetailAddress {
  street: string;
  city: string;
  state: string;
  postal_code: string;
  country_code: string;
}

export interface OrganizationDetailNotes {
  summaryUrl: string;
  detailUrl: string;
  addUrl: string;
  canWrite: boolean;
}

export interface OrganizationDetailOrganization {
  id: number;
  name: string;
  status: string;
  is_representative?: boolean;
  website: string;
  logo_url: string;
  can_view_history?: boolean;
  can_request_any?: boolean;
  can_request_membership?: boolean;
  memberships: OrganizationDetailMembership[];
  pending_memberships: MembershipReplacingEntry[];
  representative: UserSummary;
  contact_groups: OrganizationDetailContactGroup[];
  address: OrganizationDetailAddress;
  billing_notes: string;
}

export interface OrganizationDetailResponse {
  organization: OrganizationDetailOrganization;
}

export interface OrganizationDetailBootstrap {
  apiUrl: string;
  membershipRequestUrl: string;
  membershipHistoryUrl: string;
  membershipCommitteeEmail: string;
  membershipUpdateUrlTemplate: string;
  membershipTerminateUrlTemplate: string;
  sponsorshipInvoiceRegenerateUrlTemplate: string;
  sendMailUrlTemplate: string;
  membershipNotes: OrganizationDetailNotes | null;
}

export function readOrganizationDetailBootstrap(root: HTMLElement): OrganizationDetailBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.organizationDetailApiUrl);
  const membershipRequestUrl = readDatasetString(root.dataset.organizationDetailMembershipRequestUrl);
  const membershipHistoryUrl = readDatasetString(root.dataset.organizationDetailMembershipHistoryUrl);
  const membershipCommitteeEmail = readDatasetString(root.dataset.organizationDetailMembershipCommitteeEmail);
  const membershipUpdateUrlTemplate = readDatasetString(root.dataset.organizationDetailMembershipUpdateUrlTemplate);
  const membershipTerminateUrlTemplate = readDatasetString(root.dataset.organizationDetailMembershipTerminateUrlTemplate);
  const sponsorshipInvoiceRegenerateUrlTemplate = readDatasetString(root.dataset.organizationDetailSponsorshipInvoiceRegenerateUrlTemplate);
  const sendMailUrlTemplate = readDatasetString(root.dataset.organizationDetailSendMailUrlTemplate);
  if (
    !apiUrl
    || !membershipRequestUrl
    || !membershipHistoryUrl
    || !membershipCommitteeEmail
    || !membershipUpdateUrlTemplate
    || !membershipTerminateUrlTemplate
    || !sponsorshipInvoiceRegenerateUrlTemplate
  ) {
    return null;
  }

  let membershipNotes: OrganizationDetailNotes | null = null;
  const summaryUrl = readDatasetString(root.dataset.organizationDetailMembershipNotesSummaryUrl);
  const detailUrl = readDatasetString(root.dataset.organizationDetailMembershipNotesDetailUrl);
  const addUrl = readDatasetString(root.dataset.organizationDetailMembershipNotesAddUrl);
  if (summaryUrl && detailUrl && addUrl) {
    membershipNotes = {
      summaryUrl,
      detailUrl,
      addUrl,
      canWrite: readDatasetBoolean(root.dataset.organizationDetailMembershipNotesCanWrite),
    };
  }

  return {
    apiUrl,
    membershipRequestUrl,
    membershipHistoryUrl,
    membershipCommitteeEmail,
    membershipUpdateUrlTemplate,
    membershipTerminateUrlTemplate,
    sponsorshipInvoiceRegenerateUrlTemplate,
    sendMailUrlTemplate,
    membershipNotes,
  };
}
