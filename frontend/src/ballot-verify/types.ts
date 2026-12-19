import { readDatasetString } from "../shared/dataset";

export interface BallotVerifyBootstrap {
  apiUrl: string;
  // The verify API is a POST that anonymous visitors use, so the page hands over its CSRF token.
  csrfToken: string;
  verifyBallotHashUrl: string;
  verifyBallotChainUrl: string;
  verifyAuditLogUrl: string;
  // The current rules' page: no election is known before a receipt is looked up.
  algorithmUrl: string;
  auditLogUrlTemplate: string;
  publicBallotsUrlTemplate: string;
}

export interface BallotVerifyElection {
  id: number;
  name: string;
  algorithm_version: string;
}

export interface BallotVerifyCandidate {
  id: number;
  username: string;
}

export interface BallotVerifyResponse {
  is_valid_receipt: boolean;
  found: boolean;
  election: BallotVerifyElection | null;
  election_status: string;
  submitted_date: string;
  // null while the election is open: a replaced receipt must not show that its voter voted again.
  is_superseded: boolean | null;
  // Sorted by username; empty unless the ballot was found.
  candidates: BallotVerifyCandidate[];
}

export function readBallotVerifyBootstrap(root: HTMLElement): BallotVerifyBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.ballotVerifyApiUrl);
  const csrfToken = readDatasetString(root.dataset.ballotVerifyCsrfToken);
  const verifyBallotHashUrl = readDatasetString(root.dataset.ballotVerifyHashScriptUrl);
  const verifyBallotChainUrl = readDatasetString(root.dataset.ballotVerifyChainScriptUrl);
  const verifyAuditLogUrl = readDatasetString(root.dataset.ballotVerifyAuditScriptUrl);
  const algorithmUrl = readDatasetString(root.dataset.ballotVerifyAlgorithmUrl);
  const auditLogUrlTemplate = readDatasetString(root.dataset.ballotVerifyAuditLogUrlTemplate);
  const publicBallotsUrlTemplate = readDatasetString(root.dataset.ballotVerifyPublicBallotsUrlTemplate);

  if (
    !apiUrl
    || !csrfToken
    || !verifyBallotHashUrl
    || !verifyBallotChainUrl
    || !verifyAuditLogUrl
    || !algorithmUrl
    || !auditLogUrlTemplate
    || !publicBallotsUrlTemplate
  ) {
    return null;
  }

  return {
    apiUrl,
    csrfToken,
    verifyBallotHashUrl,
    verifyBallotChainUrl,
    verifyAuditLogUrl,
    algorithmUrl,
    auditLogUrlTemplate,
    publicBallotsUrlTemplate,
  };
}

/** The constants a voter pastes into verify-ballot-hash.py to recompute their ballot hash. */
export function buildVerificationSnippet(election: BallotVerifyElection, candidates: BallotVerifyCandidate[]): string {
  return [
    "# Copy/paste these values into verify-ballot-hash.py",
    `election_id = ${election.id}`,
    `# Locate your voting credential in the first email you received, titled 'Your voting credential for ${election.name}'.`,
    "candidate_ids_by_username = {",
    ...candidates.map((candidate) => `    "${candidate.username}": ${candidate.id},`),
    "}",
  ].join("\n");
}