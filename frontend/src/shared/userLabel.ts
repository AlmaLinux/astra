// FreeIPA reports the username as the full name of a user who has none.
export function hasDistinctFullName(username: string, fullName: string): boolean {
  return Boolean(fullName) && fullName !== username;
}

// "Full Name (username)", or just the username when there is no distinct full name.
export function userLabel(username: string, fullName: string): string {
  return hasDistinctFullName(username, fullName) ? `${fullName} (${username})` : username;
}
