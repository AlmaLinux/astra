import { readDatasetString } from "../shared/dataset";

export interface VoteBreakdownRow {
  votes: number;
  membership_type_name: string;
  // Set when the votes come from representing this organization.
  org_name: string | null;
}

export interface ElectionVoteCandidate {
  id: number;
  username: string;
  full_name: string;
  // The candidate's statement and link; either may be "".
  description: string;
  url: string;
}

export interface ElectionVotePayload {
  election: {
    id: number;
    name: string;
    start_datetime: string;
    end_datetime: string;
    can_submit_vote: boolean;
    voter_votes: number | null;
    algorithm_name: string;
    algorithm_version: string;
  };
  vote_weight_breakdown: VoteBreakdownRow[];
  // Where the voter's credential email really went; null when none is known to have arrived.
  credential_sent_to: string | null;
  candidates: ElectionVoteCandidate[];
}

export interface ElectionVoteBootstrap {
  apiUrl: string;
  submitApiUrl: string;
  verifyUrl: string;
}

export interface VoteSubmitSuccess {
  ok: true;
  election_id: number;
  // Where the receipt was emailed; null when it could not be.
  receipt_sent_to: string | null;
  ballot_hash: string;
  nonce: string;
  previous_chain_hash: string;
  chain_hash: string;
}

export function readElectionVoteBootstrap(root: HTMLElement): ElectionVoteBootstrap | null {
  const apiUrl = readDatasetString(root.dataset.electionVoteApiUrl);
  const submitApiUrl = readDatasetString(root.dataset.electionVoteSubmitApiUrl);
  const verifyUrl = readDatasetString(root.dataset.electionVoteVerifyUrl);
  if (apiUrl === "" || submitApiUrl === "" || verifyUrl === "") {
    return null;
  }

  return { apiUrl, submitApiUrl, verifyUrl };
}
