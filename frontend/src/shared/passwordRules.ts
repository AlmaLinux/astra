/**
 * The line under the new-password field `name`. The length is FreeIPA's, which the server puts on
 * the field (left off when the policy can't be read); the other rules are Django's validators.
 */
export function passwordRules(
  form: { fields: { name: string; attrs: Record<string, string> }[] } | null | undefined,
  name: string,
): string {
  const minLength = form?.fields.find((field) => field.name === name)?.attrs.minlength;
  return `${minLength ? `At least ${minLength} characters. ` : ""}Not only numbers, not a common password.`;
}
