// The four statistics APIs' answers, holding exactly the figures of the accepted mockups.
// Shared by the component tests and the browser tests.
import type { AccountsPayload, PeriodPayload, RenewalsPayload, TodayPayload } from "../payloads";

export const todayPayload: TodayPayload = {
  members: { total: 294, total_30_days_ago: 286 },
  waiting_for_committee: { count: 33, over_14_days: 12, oldest_days: 41 },
  waiting_for_applicant: { count: 2, days: [5, 19] },
  ending_soon: { days: 90, count: 101, renewal_requested: 14 },
  sponsorships: {
    levels: [
      { code: "platinum", name: "Platinum Sponsor", count: 1, dues_usd: 100000, ending_soon_count: 0, ending_soon_dues_usd: 0 },
      { code: "gold", name: "Gold Sponsor", count: 5, dues_usd: 85000, ending_soon_count: 1, ending_soon_dues_usd: 5000 },
      { code: "ruby", name: "Ruby Sponsor", count: 1, dues_usd: 5000, ending_soon_count: 0, ending_soon_dues_usd: 0 },
      { code: "silver", name: "Silver Sponsor", count: 12, dues_usd: 30000, ending_soon_count: 2, ending_soon_dues_usd: 5000 },
    ],
    reduced_count: 1,
    reduced_by_usd: 15000,
  },
};

/** [month, renewed, ended, asked, not yet] */
type MonthRow = [string, number, number, number, number];

function months(rows: MonthRow[]): RenewalsPayload["months"] {
  return rows.map(([month, renewed, ended, asked, not_yet]) => ({ month, renewed, ended, asked, not_yet }));
}

export const renewalsPayload: RenewalsPayload = {
  today: "2026-12-31",
  months: months([
    ["2027-01", 0, 0, 2, 0],
    ["2027-02", 0, 0, 1, 0],
    ["2027-03", 0, 0, 11, 86],
    ["2027-04", 0, 0, 0, 10],
    ["2027-05", 0, 0, 0, 87],
    ["2027-06", 0, 0, 0, 15],
    ["2027-07", 0, 0, 0, 25],
    ["2027-08", 0, 0, 0, 10],
    ["2027-09", 0, 0, 0, 3],
    ["2027-10", 0, 0, 0, 11],
    ["2027-11", 0, 0, 0, 5],
    ["2027-12", 0, 0, 0, 8],
  ]),
  ran_out: { renewed: 0, ended: 0, asked: 0, asked_months: [] },
  expiring_soon_days: 90,
  usual_decisions_per_month: 13,
  // 60 days are "about 28 requests".
  received_last_year: { requests: 170, days: 365 },
};

/** The same card half a year on, once terms have run out. */
export const renewalsInJune2027: RenewalsPayload = {
  ...renewalsPayload,
  today: "2027-06-15",
  months: months([
    ["2027-03", 79, 18, 0, 0],
    ["2027-04", 8, 2, 0, 0],
    ["2027-05", 66, 14, 7, 0],
    ["2027-06", 0, 0, 9, 6],
    ["2027-07", 0, 0, 12, 13],
    ["2027-08", 0, 0, 2, 8],
    ["2027-09", 0, 0, 0, 3],
    ["2027-10", 0, 0, 0, 11],
    ["2027-11", 0, 0, 0, 5],
    ["2027-12", 0, 0, 0, 8],
    ["2028-01", 0, 0, 0, 3],
    ["2028-02", 0, 0, 0, 1],
  ]),
  ran_out: { renewed: 153, ended: 34, asked: 7, asked_months: ["2027-05"] },
};

const PERIOD_MONTHS = ["03", "04", "05", "06", "07", "08", "09", "10", "11", "12"];
const INDIVIDUAL = [121, 150, 160, 170, 178, 196, 199, 199, 200, 201];
const MIRROR = [52, 60, 63, 66, 68, 71, 72, 73, 73, 74];
const SPONSORS = [12, 13, 14, 15, 15, 17, 18, 18, 18, 19];
const SILVER = [7, 8, 9, 9, 9, 10, 11, 11, 11, 12];
const GOLD = [4, 4, 4, 4, 4, 5, 5, 5, 5, 5];
const RUBY = [0, 0, 0, 1, 1, 1, 1, 1, 1, 1];
const PLATINUM = [1, 1, 1, 1, 1, 1, 1, 1, 1, 1];
const JOINED = [16, 14, 9, 12, 22, 7, 6, 8, 6, 9];
const LEFT = [0, 1, 2, 3, 2, 1, 2, 1, 2, 1];
const RECEIVED = [20, 41, 22, 13, 11, 13, 8, 9, 11, 17];
const DECIDED = [12, 27, 22, 14, 8, 17, 7, 8, 8, 7];

export const periodPayload: PeriodPayload = {
  from: "2026-03-01",
  to: "2026-12-31",
  bucket: "month",
  buckets: PERIOD_MONTHS.map((month, index) => ({
    start: `2026-${month}-01`,
    members: { individual: INDIVIDUAL[index], mirror: MIRROR[index], sponsorship: SPONSORS[index] },
    levels: { platinum: PLATINUM[index], gold: GOLD[index], silver: SILVER[index], ruby: RUBY[index] },
    joined: JOINED[index],
    left: LEFT[index],
    received: RECEIVED[index],
    decided: DECIDED[index],
  })),
  // In the types' sort order, as the API sends them.
  sponsor_levels: [
    { code: "platinum", name: "Platinum Sponsor", annual_dues_usd: 100000, joined: 0, left: 0 },
    { code: "gold", name: "Gold Sponsor", annual_dues_usd: 20000, joined: 1, left: 0 },
    { code: "silver", name: "Silver Sponsor", annual_dues_usd: 2500, joined: 6, left: 1 },
    { code: "ruby", name: "Ruby Sponsor", annual_dues_usd: 5000, joined: 1, left: 0 },
  ],
  imported: { count: 200, months: ["2026-03", "2026-05"], sponsors: { count: 5, months: ["2026-03", "2026-05"] } },
  requests: {
    outcomes: { approved: 111, rejected: 9, ignored: 6, withdrawn: 4 },
    decision_time: { count: 126, median_hours: 216, p90_hours: 672, on_hold_count: 21, on_hold_average_hours: 144 },
  },
};

const TOP_COUNTRIES: [string, number][] = [
  ["US", 57], ["GB", 18], ["JP", 12], ["CH", 10], ["IN", 9], ["DE", 8], ["NL", 7], ["CA", 6],
];
const OTHER_CODES = (
  "FR IT ES SE NO FI DK PL CZ AT BE IE PT GR HU RO BG HR SI SK EE LV LT BR AR CL CO MX PE AU NZ ZA KR"
).split(" ");

// 33 more countries with 61 members between them, none above the eighth.
const MEMBER_COUNTRIES = [
  ...TOP_COUNTRIES,
  ...OTHER_CODES.map((code, index): [string, number] => [code, index < 28 ? 2 : 1]),
].map(([code, count]) => ({ code, count }));

export const accountsPayload: AccountsPayload = {
  steps: { accounts: 4357, signed_coc: 1240, gave_country: 860, both: 612, individual_members: 201 },
  could_apply: 411,
  countries: {
    members: { total: 201, without_country: 13, countries: MEMBER_COUNTRIES },
    // 860 gave a country: the members' 188, and 672 more in the United States.
    accounts: {
      total: 4357,
      without_country: 3497,
      countries: MEMBER_COUNTRIES.map((entry) => (entry.code === "US" ? { code: "US", count: 729 } : entry)),
    },
  },
};
