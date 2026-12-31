// The statistics page's wording: everything that depends on the figures or the dates.
// Numbers are written with commas and days are ISO days in UTC.

import { formatUtcDate, formatUtcMonth } from "../shared/dateFormatting";
import { plural } from "../shared/plural";
import type { Imported, PeriodPayload, RenewalsPayload, TodayPayload } from "./payloads";
import { periodLabel } from "./period";

export function formatNumber(value: number): string {
  return value.toLocaleString("en-US");
}

export function formatDollars(value: number): string {
  return `$${formatNumber(value)}`;
}

/** `5` and "member" give "5 members". */
export function counted(count: number, singular: string, pluralForm?: string): string {
  return `${formatNumber(count)} ${plural(count, singular, pluralForm)}`;
}

/** A whole per cent; a part too small for 1% still shows that it is there. */
export function percent(part: number, total: number): string {
  if (part <= 0 || total <= 0) {
    return "0%";
  }
  const share = (part / total) * 100;
  return share < 1 ? "less than 1%" : `${Math.round(share)}%`;
}

/** "22 of 109, 20%", a column's part of the whole period; "0" where the period has none. */
export function partOf(part: number, total: number): string {
  return total === 0 ? "0" : `${formatNumber(part)} of ${formatNumber(total)}, ${percent(part, total)}`;
}

/** In hours below two days, in days below three weeks, else in weeks. */
export function duration(hours: number): string {
  if (hours < 48) {
    // Whole hours from the API: "within 1 hour" also covers none.
    return counted(Math.max(hours, 1), "hour");
  }
  return hours < 21 * 24 ? counted(Math.round(hours / 24), "day") : counted(Math.round(hours / 168), "week");
}

export function membersLine({ total, total_30_days_ago }: TodayPayload["members"]): string {
  const change = total - total_30_days_ago;
  if (change === 0) {
    return "As many as 30 days ago";
  }
  return `${formatNumber(Math.abs(change))} ${change > 0 ? "more" : "fewer"} than 30 days ago`;
}

export function committeeLine({ count, over_14_days, oldest_days }: TodayPayload["waiting_for_committee"]): string {
  if (count === 0 || oldest_days === null) {
    return "Nobody is waiting";
  }
  // Over two weeks and since today exclude each other: then the oldest is older than 14 days.
  const oldest = oldest_days === 0 ? "since today" : `for ${counted(oldest_days, "day")}`;
  return over_14_days === 0
    ? `The oldest ${oldest}`
    : `${formatNumber(over_14_days)} for more than 2 weeks, the oldest ${oldest}`;
}

/** From the days since each applicant was asked, ascending. */
export function applicantLine(days: number[]): string {
  if (days.length === 0) {
    return "Nobody was asked";
  }
  const [first, last] = [days[0], days[days.length - 1]];
  if (first === last) {
    return first === 0 ? "Asked today" : `Asked ${counted(first, "day")} ago`;
  }
  const from = first === 0 ? "today" : formatNumber(first);
  return `Asked ${from} ${days.length === 2 ? "and" : "to"} ${counted(last, "day")} ago`;
}

/** Null when nothing ends, so there is nothing to say. */
export function endingLine({ count, renewal_requested }: TodayPayload["ending_soon"]): string | null {
  if (count === 0) {
    return null;
  }
  if (renewal_requested === 0) {
    return "Nobody has asked to renew yet";
  }
  const rest = count - renewal_requested;
  return rest === 0
    ? "All have asked to renew"
    : `${formatNumber(renewal_requested)} ${plural(renewal_requested, "has", "have")} asked to renew, `
      + `${formatNumber(rest)} ${plural(rest, "hasn't", "haven't")}`;
}

/** "March", for "2026-03" or a day in it. */
function monthName(month: string): string {
  return formatUtcMonth(month).split(" ")[0];
}

export function monthTotal({ renewed, ended, asked, not_yet }: RenewalsPayload["months"][number]): number {
  return renewed + ended + asked + not_yet;
}

interface MonthTotal {
  month: string;
  total: number;
}

/** "March", or "March 2028" for a month so far from `today`'s that its name alone means an earlier one. */
function comingMonth(month: string, today: string): string {
  const count = (day: string): number => Number(day.slice(0, 4)) * 12 + Number(day.slice(5, 7));
  return count(month) - count(today) >= 12 ? formatUtcMonth(month) : monthName(month);
}

/** "97 memberships end in March and 87 in May." */
function endingIn(peaks: MonthTotal[], today: string): string {
  const [first, second] = peaks;
  const head =
    `${counted(first.total, "membership")} ${plural(first.total, "ends", "end")} in ${comingMonth(first.month, today)}`;
  return second ? `${head} and ${formatNumber(second.total)} in ${comingMonth(second.month, today)}.` : `${head}.`;
}

/** What still waits of the memberships that have run out, and who left. */
function leftAndWaiting({ ended, asked, asked_months }: RenewalsPayload["ran_out"]): string | null {
  const parts: string[] = [];
  if (ended > 0) {
    parts.push(`${counted(ended, "member")} left`);
  }
  if (asked > 0) {
    const month = asked_months.length === 1 ? `${monthName(asked_months[0])} ` : "";
    parts.push(`${formatNumber(asked)} ${month}${plural(asked, "renewal")} still ${plural(asked, "waits", "wait")} for the committee`);
  }
  return parts.length === 0 ? null : `${parts.join(", and ")}.`;
}

/** The sentence above the renewals: the part in bold, and what follows it; null when there is nothing to say. */
export function renewalsSentence(payload: RenewalsPayload): { lead: string; rest: string[] } | null {
  const months = payload.months.map((month) => ({ month: month.month, total: monthTotal(month) }));
  const coming = months.filter(({ month }) => month >= payload.today.slice(0, 7));
  // A usual number that rounds to none says nothing and sets no measure for a peak.
  const usual = payload.usual_decisions_per_month || null;
  // A peak has twice the decisions of a usual month; without that figure, of the average month.
  const threshold = 2 * (usual ?? months.reduce((sum, { total }) => sum + total, 0) / months.length);
  const peaks = coming
    .filter(({ total }) => total > 0 && total >= threshold)
    .sort((a, b) => b.total - a.total)
    .slice(0, 2)
    .sort((a, b) => a.month.localeCompare(b.month));

  const { renewed, ended } = payload.ran_out;
  const rest = leftAndWaiting(payload.ran_out);
  if (renewed + ended > 0) {
    return {
      lead: `${percent(renewed, renewed + ended)} of the memberships that ended since ${monthName(months[0].month)} were renewed.`,
      rest: [...(rest === null ? [] : [rest]), ...(peaks.length ? [endingIn(peaks, payload.today)] : [])],
    };
  }

  const busiest = coming.reduce((most, month) => (month.total > most.total ? month : most), coming[0]);
  if (busiest.total === 0) {
    return rest === null ? null : { lead: rest, rest: [] };
  }
  return {
    lead: peaks.length
      ? endingIn(peaks, payload.today)
      : `The most memberships end in ${comingMonth(busiest.month, payload.today)}: ${formatNumber(busiest.total)}.`,
    rest: usual === null ? [] : [`The committee usually decides about ${counted(usual, "request")} a month.`],
  };
}

function joinWords(words: string[]): string {
  return words.length < 2 ? words.join("") : `${words.slice(0, -1).join(", ")} and ${words[words.length - 1]}`;
}

/** A year is named where it is not the current one, once if it is the same for every month. */
export function importedLine(
  { count, months }: Imported,
  today: string,
  noun: "member" | "sponsor" = "member",
): string | null {
  if (count === 0) {
    return null;
  }
  const thisYear = today.slice(0, 4);
  const years = new Set(months.map((month) => month.slice(0, 4)));
  const otherYear = years.size === 1 && !years.has(thisYear) ? ` ${[...years][0]}` : "";
  const names = months.map((month) =>
    otherYear || month.startsWith(thisYear) ? monthName(month) : formatUtcMonth(month),
  );
  return `Without the ${counted(count, noun)} imported in ${joinWords(names)}${otherYear}.`;
}

/** "Nov 2", with the year where it is not `currentYear`. */
function shortDay(day: string, currentYear: string): string {
  return day.startsWith(currentYear) ? formatUtcDate(day).replace(/, \d{4}$/, "") : formatUtcDate(day);
}

export function sinceHeading(
  period: Pick<PeriodPayload, "bucket" | "from" | "to">,
  preset: "90" | "365" | "all" | "custom",
  today: string,
): string {
  if (period.to < today) {
    return "Joined and left";
  }
  if (preset === "all") {
    return "Joined and left since the start";
  }
  const thisYear = today.slice(0, 4);
  const since = period.bucket !== "month"
    ? shortDay(period.from, thisYear)
    : period.from.startsWith(thisYear) ? monthName(period.from) : formatUtcMonth(period.from);
  return `Joined and left since ${since}`;
}

/** What a bucket is called in a tip or a table; `end` for the figures taken at its end. */
export function bucketTitle(bucket: PeriodPayload["bucket"], start: string, options: { end?: boolean } = {}): string {
  const name = bucket === "month" ? formatUtcMonth(start) : formatUtcDate(start);
  if (options.end) {
    return bucket === "week" ? `End of the week of ${name}` : `End of ${name}`;
  }
  return bucket === "week" ? `Week of ${name}` : name;
}

/** A sponsor level's name without the " Sponsor" its membership type ends in. */
export function levelName(typeName: string): string {
  return typeName.replace(/ Sponsor$/, "");
}

/** The range of a chart over time, and where its last figures stand, for its summary. */
export function rangeWords(bucket: PeriodPayload["bucket"], from: string, to: string): { span: string; at: string } {
  if (bucket !== "month") {
    return { span: periodLabel(from, to), at: `on ${formatUtcDate(to).replace(/, \d{4}$/, "")}` };
  }
  const last = formatUtcMonth(to);
  const sameYear = from.slice(0, 4) === to.slice(0, 4);
  const first = sameYear ? monthName(from) : formatUtcMonth(from);
  return { span: from.slice(0, 7) === to.slice(0, 7) ? last : `${first} to ${last}`, at: `in ${monthName(to)}` };
}

/**
 * The labels under a time axis that shows every `step`th bucket, "" for the others. Where `dated`,
 * the first one shown of each year names it, whatever is left out.
 */
function axisLabels(
  days: string[],
  { short, long, step, dated }: {
    short: (day: string) => string;
    long: (day: string) => string;
    step: number;
    dated: boolean;
  },
): string[] {
  let year = "";
  return days.map((day, index) => {
    if (index % step) {
      return "";
    }
    const label = dated && day.slice(0, 4) !== year ? long(day) : short(day);
    year = day.slice(0, 4);
    return label;
  });
}

/** "Mar 26" for the first month shown of a year, else "Mar". */
export function monthLabels(months: string[], step = 1, dated = true): string[] {
  const short = (month: string): string => monthName(month).slice(0, 3);
  return axisLabels(months, { short, long: (month) => `${short(month)} ${month.slice(2, 4)}`, step, dated });
}

/**
 * The labels under a chart over time. Bars within one year need no year on their months, and days
 * and weeks only where the period crosses into another.
 */
export function bucketLabels(
  { bucket, buckets }: Pick<PeriodPayload, "bucket" | "buckets">,
  { bars = false, step = 1 }: { bars?: boolean; step?: number } = {},
): string[] {
  const starts = buckets.map(({ start }) => start);
  const oneYear = new Set(starts.map((start) => start.slice(0, 4))).size === 1;
  if (bucket !== "month") {
    const short = (day: string): string => formatUtcDate(day).replace(/, \d{4}$/, "");
    return axisLabels(starts, { short, long: formatUtcDate, step, dated: !oneYear });
  }
  return monthLabels(starts, step, !(bars && oneYear));
}
