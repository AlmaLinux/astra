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
  tallied: "Results",
};

export interface ElectionStatusBadge {
  label: string;
  class: string;
  // Still open: voting goes on until a manager closes the election.
  isPastEnd: boolean;
}

/** The one status the list and the election page show. */
export function electionStatus(status: string, endDatetime: string): ElectionStatusBadge {
  if (status === "open") {
    return new Date(endDatetime) < new Date()
      ? { label: "Past end date", class: "text-bg-warning", isPastEnd: true }
      : { label: STATUS_LABELS.open, class: "text-bg-success", isPastEnd: false };
  }
  return { label: STATUS_LABELS[status] ?? status, class: "text-bg-secondary", isPastEnd: false };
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