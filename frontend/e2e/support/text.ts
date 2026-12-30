// Matches a URL ending in `value` taken literally (reset-state routes carry `?`, `.` and `+`).
export function endingWith(value: string): RegExp {
  return new RegExp(`${value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}$`);
}

// A waiting request as its sender reads it. A sender on the committee (regular01, once the committee reset
// has run on the same stack) gets the committee's wording instead.
export const WAITING_STATUS = /^(Under review|Pending)$/;
