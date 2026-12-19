/**
 * An href that is safe to link to for a user-supplied URL, or null.
 *
 * Only http(s) is linkable (a stored `javascript:` or `data:` URL must never become a live link);
 * protocol-relative and bare hosts are upgraded to https.
 */
export function safeExternalHref(url: string): string | null {
  const value = String(url || "").trim();
  if (!value) {
    return null;
  }

  if (value.startsWith("//")) {
    try {
      const parsed = new URL(`https:${value}`);
      return parsed.hostname ? `https:${value}` : null;
    } catch {
      return null;
    }
  }

  try {
    const parsed = new URL(value);
    if ((parsed.protocol === "http:" || parsed.protocol === "https:") && parsed.hostname) {
      return value;
    }
    return null;
  } catch {
    try {
      const parsed = new URL(`https://${value}`);
      return parsed.hostname ? `https://${value}` : null;
    } catch {
      return null;
    }
  }
}
