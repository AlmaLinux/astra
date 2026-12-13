import { readDatasetString } from "../shared/dataset";

export interface ElectionsTurnoutReportBootstrap {
  apiUrl: string;
  electionsUrl: string;
}

export interface ElectionsTurnoutReportRow {
  election: {
    id: number;
    name: string;
    status: string;
    start_datetime: string;
  };
  eligible_count: number;
  eligible_weight: number;
  participating_count: number;
  participating_weight: number;
  turnout_count_pct: number;
  turnout_weight_pct: number;
  candidates_count: number;
  seats: number;
  contest_ratio: number;
  credentials_issued: boolean;
}

export interface ElectionsTurnoutReportResponse {
  rows: ElectionsTurnoutReportRow[];
}

export function readElectionsTurnoutReportBootstrap(root: HTMLElement): ElectionsTurnoutReportBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.electionsTurnoutReportApiUrl);
  const electionsUrl = readDatasetString(root.dataset.electionsTurnoutReportElectionsUrl);

  if (!apiUrl || !electionsUrl) {
    return null;
  }

  return { apiUrl, electionsUrl };
}