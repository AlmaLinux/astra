import { plural } from "../shared/plural";

/** Below this many days a period says little. */
const SHORT_PERIOD_DAYS = 90;

/** The sentence under the date picker's calendar, from the requests per day over the last year. */
export function periodSummary(requestsPerDay: number | null): (days: number) => string {
  return (days) => {
    let sentence = `${days.toLocaleString("en-US")} ${plural(days, "day")}`;
    if (requestsPerDay !== null) {
      const requests = Math.round(requestsPerDay * days);
      sentence += `, about ${requests.toLocaleString("en-US")} ${plural(requests, "request")}`;
    }
    return days < SHORT_PERIOD_DAYS ? `${sentence}. Periods this short mostly show chance.` : `${sentence}.`;
  };
}
