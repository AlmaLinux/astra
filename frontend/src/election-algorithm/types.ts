import { readDatasetString } from "../shared/dataset";
import { readVerificationScriptUrls, type VerificationScriptUrls } from "../shared/electionVerification";

export interface ElectionAlgorithmBootstrap extends VerificationScriptUrls {
  version: string;
  // The name the rules of this version were published under.
  name: string;
  versions: string[];
}

export function readElectionAlgorithmBootstrap(root: HTMLElement): ElectionAlgorithmBootstrap | null {
  const version = readDatasetString(root.dataset.electionAlgorithmVersion);
  const name = readDatasetString(root.dataset.electionAlgorithmName);
  const versions = readDatasetString(root.dataset.electionAlgorithmVersions)
    .split(",")
    .filter((item) => item !== "");
  const scriptUrls = readVerificationScriptUrls(root);

  if (!version || !name || versions.length === 0 || !scriptUrls) {
    return null;
  }

  return { version, name, versions, ...scriptUrls };
}

export const RUNBOOK_PATH = "docs/runbooks/meek-stv-elections.md";
