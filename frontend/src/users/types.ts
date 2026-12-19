import { readDatasetString } from "../shared/dataset";
import type { PaginationPayload } from "../shared/pagination";
import type { UserSummaryWithAvatar } from "../shared/types";

export interface UsersGridResponse {
  users: UserSummaryWithAvatar[];
  pagination: PaginationPayload;
}

export interface UsersBootstrap {
  usersApiUrl: string;
}

export function readUsersBootstrap(root: HTMLElement): UsersBootstrap | null {
  const usersApiUrl = readDatasetString(root.dataset.usersApiUrl);
  if (!usersApiUrl) {
    return null;
  }

  return {
    usersApiUrl,
  };
}
