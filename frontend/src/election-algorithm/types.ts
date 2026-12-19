import { readDatasetString } from "../shared/dataset";

export interface ElectionAlgorithmBootstrap {
  version: string;
  versions: string[];
  // Repository URL of the commit the site runs, ending in "/".
  sourceUrl: string;
  verifyBallotHashUrl: string;
  verifyBallotChainUrl: string;
  verifyAuditLogUrl: string;
}

export function readElectionAlgorithmBootstrap(root: HTMLElement): ElectionAlgorithmBootstrap | null {
  const version = readDatasetString(root.dataset.electionAlgorithmVersion);
  const versions = readDatasetString(root.dataset.electionAlgorithmVersions)
    .split(",")
    .filter((item) => item !== "");
  const sourceUrl = readDatasetString(root.dataset.electionAlgorithmSourceUrl);
  const verifyBallotHashUrl = readDatasetString(root.dataset.electionAlgorithmVerifyBallotHashUrl);
  const verifyBallotChainUrl = readDatasetString(root.dataset.electionAlgorithmVerifyBallotChainUrl);
  const verifyAuditLogUrl = readDatasetString(root.dataset.electionAlgorithmVerifyAuditLogUrl);

  if (
    !version ||
    versions.length === 0 ||
    !sourceUrl ||
    !verifyBallotHashUrl ||
    !verifyBallotChainUrl ||
    !verifyAuditLogUrl
  ) {
    return null;
  }

  return { version, versions, sourceUrl, verifyBallotHashUrl, verifyBallotChainUrl, verifyAuditLogUrl };
}

export const RUNBOOK_PATH = "docs/runbooks/meek-stv-elections.md";
