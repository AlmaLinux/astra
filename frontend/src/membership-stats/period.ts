// The period of the charts over time, as the page's address and the period API name it:
// nothing for the last 12 months, `days=90`, `days=all`, or `from` and `to`.

import { formatUtcDate, shiftIsoDay } from "../shared/dateFormatting";
import { readRouteParams } from "../shared/routeQuery";

export type Period = { days: "90" | "365" | "all" } | { from: string; to: string };

export const DEFAULT_PERIOD: Period = { days: "365" };

/** Anything the API would refuse, or no longer offers, is the default period. */
export function parsePeriod(search: string): Period {
  const params = readRouteParams(search);
  const days = params.get("days");
  if (days === "90" || days === "all") {
    return { days };
  }
  const from = params.get("from") ?? "";
  const to = params.get("to") ?? "";
  if (days === null && shiftIsoDay(from, 0) && shiftIsoDay(to, 0) && from <= to) {
    return { from, to };
  }
  return DEFAULT_PERIOD;
}

export function periodQuery(period: Period): string {
  if ("from" in period) {
    return `?${new URLSearchParams(period)}`;
  }
  return period.days === "365" ? "" : `?days=${period.days}`;
}

/** "Nov 2 to Dec 31, 2026", or "Nov 2, 2025 to Jan 5, 2026". */
export function periodLabel(from: string, to: string): string {
  const start = formatUtcDate(from);
  const sameYear = from.slice(0, 4) === to.slice(0, 4);
  return `${sameYear ? start.replace(/, \d{4}$/, "") : start} to ${formatUtcDate(to)}`;
}
