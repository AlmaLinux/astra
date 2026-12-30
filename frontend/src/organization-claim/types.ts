// "own": the viewer already represents the organization the link is for. A link that can't be used
// for any reason is "invalid", which names no organization.
export type OrganizationClaimState = "invalid" | "own" | "ready";

export interface OrganizationClaimBootstrap {
  state: OrganizationClaimState;
  membershipCommitteeEmail: string;
  organizationName: string;
  // 0 when the state names no organization.
  organizationId: number;
  organizationWebsite: string;
  organizationContactEmail: string;
  apiUrl: string;
}

// The claim API's answers beyond the shared {ok, error, errors} contract.
export interface OrganizationClaimResponse {
  organization_id?: number;
  // Set when the claim link is no longer usable.
  state?: "invalid";
}

function readString(root: HTMLElement, name: string): string {
  return root.dataset[name] || "";
}

export function readOrganizationClaimBootstrap(root: HTMLElement): OrganizationClaimBootstrap | null {
  const state = readString(root, "claimState");
  if (state !== "invalid" && state !== "own" && state !== "ready") {
    return null;
  }

  return {
    state,
    membershipCommitteeEmail: readString(root, "membershipCommitteeEmail"),
    organizationName: readString(root, "organizationName"),
    organizationId: Number(readString(root, "organizationId")),
    organizationWebsite: readString(root, "organizationWebsite"),
    organizationContactEmail: readString(root, "organizationContactEmail"),
    apiUrl: readString(root, "organizationClaimApiUrl"),
  };
}
