// What the page's template hands over: the four statistics APIs, and the requests page for those
// who may open it (else "").

export interface MembershipStatsBootstrap {
  todayUrl: string;
  renewalsUrl: string;
  periodUrl: string;
  accountsUrl: string;
  requestsUrl: string;
}

export function readMembershipStatsBootstrap(root: HTMLElement): MembershipStatsBootstrap | null {
  const {
    membershipStatsTodayUrl: todayUrl,
    membershipStatsRenewalsUrl: renewalsUrl,
    membershipStatsPeriodUrl: periodUrl,
    membershipStatsAccountsUrl: accountsUrl,
    membershipStatsRequestsUrl: requestsUrl = "",
  } = root.dataset;
  return todayUrl && renewalsUrl && periodUrl && accountsUrl
    ? { todayUrl, renewalsUrl, periodUrl, accountsUrl, requestsUrl }
    : null;
}
