import { readDatasetString } from "../shared/dataset";

export interface ElectionAlgorithmBootstrap {
  version: string;
  // The name the rules of this version were published under.
  name: string;
  versions: string[];
  // Repository URL of the commit the site runs, ending in "/".
  sourceUrl: string;
  verifyBallotHashUrl: string;
  verifyBallotChainUrl: string;
  verifyAuditLogUrl: string;
  verifyTallyUrl: string;
}

export function readElectionAlgorithmBootstrap(root: HTMLElement): ElectionAlgorithmBootstrap | null {
  const version = readDatasetString(root.dataset.electionAlgorithmVersion);
  const name = readDatasetString(root.dataset.electionAlgorithmName);
  const versions = readDatasetString(root.dataset.electionAlgorithmVersions)
    .split(",")
    .filter((item) => item !== "");
  const sourceUrl = readDatasetString(root.dataset.electionAlgorithmSourceUrl);
  const verifyBallotHashUrl = readDatasetString(root.dataset.electionAlgorithmVerifyBallotHashUrl);
  const verifyBallotChainUrl = readDatasetString(root.dataset.electionAlgorithmVerifyBallotChainUrl);
  const verifyAuditLogUrl = readDatasetString(root.dataset.electionAlgorithmVerifyAuditLogUrl);
  const verifyTallyUrl = readDatasetString(root.dataset.electionAlgorithmVerifyTallyUrl);

  if (
    !version ||
    !name ||
    versions.length === 0 ||
    !sourceUrl ||
    !verifyBallotHashUrl ||
    !verifyBallotChainUrl ||
    !verifyAuditLogUrl ||
    !verifyTallyUrl
  ) {
    return null;
  }

  return { version, name, versions, sourceUrl, verifyBallotHashUrl, verifyBallotChainUrl, verifyAuditLogUrl, verifyTallyUrl };
}

export const RUNBOOK_PATH = "docs/runbooks/meek-stv-elections.md";
