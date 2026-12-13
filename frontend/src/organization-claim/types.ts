export type OrganizationClaimState = "invalid" | "already_claimed" | "ready";

export interface OrganizationClaimBootstrap {
  state: OrganizationClaimState;
  membershipCommitteeEmail: string;
  organizationName: string;
  organizationWebsite: string;
  organizationContactEmail: string;
  apiUrl: string;
}

// The claim API's answers beyond the shared {ok, error, errors} contract.
export interface OrganizationClaimResponse {
  organization_id?: number;
  // Set when the claim link is no longer usable.
  state?: Exclude<OrganizationClaimState, "ready">;
}

function readString(root: HTMLElement, name: string): string {
  return root.dataset[name] || "";
}

export function readOrganizationClaimBootstrap(root: HTMLElement): OrganizationClaimBootstrap | null {
  const state = readString(root, "claimState");
  if (state !== "invalid" && state !== "already_claimed" && state !== "ready") {
    return null;
  }

  return {
    state,
    membershipCommitteeEmail: readString(root, "membershipCommitteeEmail"),
    organizationName: readString(root, "organizationName"),
    organizationWebsite: readString(root, "organizationWebsite"),
    organizationContactEmail: readString(root, "organizationContactEmail"),
    apiUrl: readString(root, "organizationClaimApiUrl"),
  };
}
