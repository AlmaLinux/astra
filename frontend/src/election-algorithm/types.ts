import { readDatasetString } from "../shared/dataset";

export interface ElectionAlgorithmBootstrap {
  runbookUrl: string;
  verifyBallotHashUrl: string;
  verifyBallotChainUrl: string;
  verifyAuditLogUrl: string;
}

export function readElectionAlgorithmBootstrap(root: HTMLElement): ElectionAlgorithmBootstrap | null {
  const runbookUrl = readDatasetString(root.dataset.electionAlgorithmRunbookUrl);
  const verifyBallotHashUrl = readDatasetString(root.dataset.electionAlgorithmVerifyBallotHashUrl);
  const verifyBallotChainUrl = readDatasetString(root.dataset.electionAlgorithmVerifyBallotChainUrl);
  const verifyAuditLogUrl = readDatasetString(root.dataset.electionAlgorithmVerifyAuditLogUrl);

  if (!runbookUrl || !verifyBallotHashUrl || !verifyBallotChainUrl || !verifyAuditLogUrl) {
    return null;
  }

  return {
    runbookUrl,
    verifyBallotHashUrl,
    verifyBallotChainUrl,
    verifyAuditLogUrl,
  };
}