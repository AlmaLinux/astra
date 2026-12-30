import { readDatasetString } from "../shared/dataset";
import type { PaginationPayload } from "../shared/pagination";

export interface ElectionListItem {
  id: number;
  name: string;
  description: string;
  status: string;
  start_datetime: string;
  end_datetime: string;
  // The viewer's own, and only while voting is open.
  can_vote: boolean;
  has_voted: boolean;
}

const STATUS_LABELS: Record<string, string> = {
  draft: "Draft",
  open: "Open",
  closed: "Closed",
  tallied: "Tallied",
};

export function electionStatusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status;
}

export interface ElectionsResponse {
  items: ElectionListItem[];
  pagination: PaginationPayload;
}

export interface ElectionsBootstrap {
  apiUrl: string;
  editUrlTemplate: string;
}

export function readElectionsBootstrap(root: HTMLElement): ElectionsBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.electionsApiUrl);
  const editUrlTemplate = readDatasetString(root.dataset.electionsEditUrlTemplate);
  if (!apiUrl || !editUrlTemplate) {
    return null;
  }
  return { apiUrl, editUrlTemplate };
}