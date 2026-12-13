/** `singular` for a count of exactly 1, otherwise `pluralForm` (by default `singular` + "s"). */
export function plural(count: number, singular: string, pluralForm = `${singular}s`): string {
  return count === 1 ? singular : pluralForm;
}
