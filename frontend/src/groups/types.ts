import { readDatasetString } from "../shared/dataset";
import type { PaginationPayload } from "../shared/pagination";

export interface GroupListItem {
  cn: string;
  description: string;
  member_count: number;
}

export interface GroupsResponse {
  q: string;
  items: GroupListItem[];
  pagination: PaginationPayload;
}

export interface GroupsBootstrap {
  apiUrl: string;
}

export function readGroupsBootstrap(root: HTMLElement): GroupsBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.groupsApiUrl);
  if (!apiUrl) {
    return null;
  }
  return { apiUrl };
}
