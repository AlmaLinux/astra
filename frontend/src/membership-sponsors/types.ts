import { readDatasetPositiveInt } from "../shared/dataset";

export interface MembershipSponsorsBootstrap {
  apiUrl: string;
  pageSize: number;
  initialQ: string;
}

export interface SponsorRow {
  membership_id: number;
  organization: {
    id: number;
    name: string;
  };
  representative: {
    username: string;
    full_name: string;
  };
  sponsorship_level: string;
  dues_usd: number;
  dues_reason: string | null;
  days_left: number;
  is_expiring_soon: boolean;
  expires_at: string;
}

export function readMembershipSponsorsBootstrap(root: HTMLElement): MembershipSponsorsBootstrap | null {
  const {
    membershipSponsorsApiUrl,
    membershipSponsorsPageSize,
    membershipSponsorsInitialQ,
  } = root.dataset;

  if (!membershipSponsorsApiUrl) {
    return null;
  }

  const pageSize = readDatasetPositiveInt(membershipSponsorsPageSize);
  if (pageSize === null) {
    return null;
  }

  return {
    apiUrl: membershipSponsorsApiUrl,
    pageSize,
    initialQ: String(membershipSponsorsInitialQ || ""),
  };
}
