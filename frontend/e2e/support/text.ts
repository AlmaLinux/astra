// Matches a URL ending in `value` taken literally (reset-state routes carry `?`, `.` and `+`).
export function endingWith(value: string): RegExp {
  return new RegExp(`${value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}$`);
}
