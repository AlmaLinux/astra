import type { OrganizationDetailInvoice } from "../organization-detail/types";
import type { MembershipResponse } from "../shared/components/MembershipResponseAnswer.vue";
import type { PagedTablePayload } from "../shared/composables/usePagedTable";
import { readDatasetPositiveInt } from "../shared/dataset";

export interface MembershipAuditLogBootstrap {
  apiUrl: string;
  pageSize: number;
  initialQ: string;
  initialUsername: string;
  initialOrganization: string;
}

export interface AuditLogTarget {
  kind: "user" | "organization";
  id: number | null;
  name: string;
  deleted: boolean;
}

export interface AuditLogRequestInfo {
  request_id: number;
  responses: MembershipResponse[];
}

export interface AuditLogRow {
  log_id: number;
  created_at: string;
  actor_username: string;
  target: AuditLogTarget;
  membership_name: string;
  action: string;
  expires_at: string | null;
  request: AuditLogRequestInfo | null;
  invoice: OrganizationDetailInvoice | null;
  representative: AuditLogRepresentativeChange | null;
  // Rejection reason, or the RFI message of an on_hold.
  reason: string | null;
  previous_expires_at: string | null;
  dues: AuditLogDuesChange | null;
  termination_reason_category: string | null;
}

export interface AuditLogPayload extends PagedTablePayload<AuditLogRow> {
  // False when a search could not look at names (the user directory was unavailable).
  names_searched: boolean;
}

export interface AuditLogDuesChange {
  // What the sponsor pays per year, before and after; default_usd is the tier's standard price.
  old_usd: number;
  new_usd: number;
  default_usd: number;
}

export interface AuditLogRepresentativeChange {
  // Empty when the organization had no representative (old) or was left without one (new).
  old: string;
  new: string;
}

export function readMembershipAuditLogBootstrap(root: HTMLElement): MembershipAuditLogBootstrap | null {
  const {
    membershipAuditLogApiUrl,
    membershipAuditLogPageSize,
    membershipAuditLogInitialQ,
    membershipAuditLogInitialUsername,
    membershipAuditLogInitialOrganization,
  } = root.dataset;

  if (!membershipAuditLogApiUrl) {
    return null;
  }

  const pageSize = readDatasetPositiveInt(membershipAuditLogPageSize);
  if (pageSize === null) {
    return null;
  }

  return {
    apiUrl: membershipAuditLogApiUrl,
    pageSize,
    initialQ: String(membershipAuditLogInitialQ || ""),
    initialUsername: String(membershipAuditLogInitialUsername || ""),
    initialOrganization: String(membershipAuditLogInitialOrganization || ""),
  };
}
