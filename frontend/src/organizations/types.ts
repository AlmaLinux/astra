import type { WidgetOrganizationMembership } from "../shared/components/WidgetOrganization.vue";
import { readDatasetString } from "../shared/dataset";
import type { PaginationPayload } from "../shared/pagination";

export interface OrganizationCardItem {
  id: number;
  name: string;
  status: string;
  logo_url: string;
  link_to_detail: boolean;
  memberships: WidgetOrganizationMembership[];
}

export interface OrganizationsCardPayload {
  q: string;
  items: OrganizationCardItem[];
  pagination: PaginationPayload;
}

export interface OrganizationsResponse {
  can_manage_memberships: boolean;
  my_organization: OrganizationCardItem | null;
  sponsor_card: OrganizationsCardPayload;
  mirror_card: OrganizationsCardPayload;
}

export interface OrganizationsBootstrap {
  apiUrl: string;
  createUrl: string;
}

export function readOrganizationsBootstrap(root: HTMLElement): OrganizationsBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.organizationsApiUrl);
  const createUrl = readDatasetString(root.dataset.organizationsCreateUrl);
  if (!apiUrl || !createUrl) {
    return null;
  }
  return { apiUrl, createUrl };
}
