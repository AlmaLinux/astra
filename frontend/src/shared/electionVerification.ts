import { readDatasetString } from "./dataset";

/** Where to get the election verification scripts, from `core/_verification_script_attrs.html`. */
export interface VerificationScriptUrls {
  // Repository URL of the commit the site runs, ending in "/".
  sourceUrl: string;
  verifyBallotHashUrl: string;
  verifyBallotChainUrl: string;
  verifyAuditLogUrl: string;
  verifyTallyUrl: string;
}

export interface VerificationCandidate {
  id: number;
  username: string;
}

export function readVerificationScriptUrls(root: HTMLElement): VerificationScriptUrls | null {
  const urls = {
    sourceUrl: readDatasetString(root.dataset.verificationSourceUrl),
    verifyBallotHashUrl: readDatasetString(root.dataset.verificationBallotHashUrl),
    verifyBallotChainUrl: readDatasetString(root.dataset.verificationBallotChainUrl),
    verifyAuditLogUrl: readDatasetString(root.dataset.verificationAuditLogUrl),
    verifyTallyUrl: readDatasetString(root.dataset.verificationTallyUrl),
  };
  return Object.values(urls).every((url) => url !== "") ? urls : null;
}

/** The constants a voter pastes into verify-ballot-hash.py to recompute their ballot hash. */
export function buildVerificationSnippet(election: { id: number; name: string }, candidates: VerificationCandidate[]): string {
  return [
    "# Copy/paste these values into verify-ballot-hash.py",
    `election_id = ${election.id}`,
    `# Locate your voting credential in the first email you received, titled 'Your voting credential for ${election.name}'.`,
    "candidate_ids_by_username = {",
    ...candidates.map((candidate) => `    "${candidate.username}": ${candidate.id},`),
    "}",
  ].join("\n");
}
