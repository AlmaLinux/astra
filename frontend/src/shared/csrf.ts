// Production serves the cookie as `__Host-csrftoken` (Secure); the plain-http dev stack as `csrftoken`.
const CSRF_COOKIE_NAMES = ["__Host-csrftoken", "csrftoken"];

/**
 * Read the Django CSRF token from its cookie.
 */
export function readCsrfToken(): string {
  const cookies = document.cookie.split(";").map((cookie) => cookie.trim());
  for (const name of CSRF_COOKIE_NAMES) {
    const match = cookies.find((cookie) => cookie.startsWith(`${name}=`));
    if (match !== undefined) {
      return decodeURIComponent(match.slice(name.length + 1));
    }
  }
  return "";
}
