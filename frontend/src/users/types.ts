import { readDatasetString } from "../shared/dataset";
import type { PaginationPayload } from "../shared/pagination";

export interface UsersGridItem {
  username: string;
  full_name: string;
  avatar_url: string;
}

export interface UsersGridResponse {
  users: UsersGridItem[];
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
