// What the four statistics APIs answer (core/views_membership/statistics.py).

export interface TodayPayload {
  members: { total: number; total_30_days_ago: number };
  waiting_for_committee: { count: number; over_14_days: number; oldest_days: number | null };
  waiting_for_applicant: { count: number; days: number[] };
  ending_soon: { days: number; count: number; renewal_requested: number };
  sponsorships: {
    levels: {
      code: string;
      name: string;
      count: number;
      dues_usd: number;
      ending_soon_count: number;
      ending_soon_dues_usd: number;
    }[];
    reduced_count: number;
    reduced_by_usd: number;
  };
}

export interface RenewalsPayload {
  today: string;
  months: { month: string; renewed: number; ended: number; asked: number; not_yet: number }[];
  ran_out: { renewed: number; ended: number; asked: number; asked_months: string[] };
  expiring_soon_days: number;
  usual_decisions_per_month: number | null;
  received_last_year: { requests: number; days: number };
}

export type MemberCategory = "individual" | "mirror" | "sponsorship";

/** Memberships an import started, and the months it ran in. */
export interface Imported {
  count: number;
  months: string[];
}

export interface PeriodPayload {
  from: string;
  to: string;
  bucket: "day" | "week" | "month";
  buckets: {
    start: string;
    members: Record<MemberCategory, number>;
    levels: Record<string, number>;
    joined: number;
    left: number;
    received: number;
    decided: number;
  }[];
  sponsor_levels: { code: string; name: string; annual_dues_usd: number; joined: number; left: number }[];
  imported: Imported & { sponsors: Imported };
  requests: {
    outcomes: { approved: number; rejected: number; ignored: number; withdrawn: number };
    decision_time: {
      count: number;
      median_hours: number | null;
      p90_hours: number | null;
      on_hold_count: number;
      on_hold_average_hours: number | null;
    };
  };
}

export interface CountryList {
  total: number;
  without_country: number;
  countries: { code: string; count: number }[];
}

export interface AccountsPayload {
  steps: { accounts: number; signed_coc: number; gave_country: number; both: number; individual_members: number };
  could_apply: number;
  countries: { members: CountryList; accounts: CountryList };
}
