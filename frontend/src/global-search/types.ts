import { readDatasetBoolean, readDatasetString } from "../shared/dataset";

export interface GlobalSearchBootstrap {
  apiUrl: string;
  // The users list, which the list's last row opens with the typed text.
  usersUrl: string;
  // Whether the viewer may search users and organizations too; otherwise only groups.
  hasDirectoryAccess: boolean;
}

// core.views_search.global_search_api; users and orgs are absent without directory access.
export interface GlobalSearchPayload {
  users?: Array<{ username: string; full_name: string }>;
  groups: Array<{ cn: string; description: string }>;
  orgs?: Array<{ id: number; name: string }>;
}

export function readGlobalSearchBootstrap(root: HTMLElement): GlobalSearchBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.globalSearchApiUrl);
  const usersUrl = readDatasetString(root.dataset.globalSearchUsersUrl);
  if (!apiUrl || !usersUrl) {
    return null;
  }
  return { apiUrl, usersUrl, hasDirectoryAccess: readDatasetBoolean(root.dataset.globalSearchDirectoryAccess) };
}
