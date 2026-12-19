// Shared by the Vitest suites; the always-on fixtures live in setup.ts.

/**
 * The mount point a page shell renders: a div with `rootAttribute` (e.g. "data-groups-root") plus the page's
 * data attributes, and optionally an embedded `<script type="application/json" id=...>` payload.
 */
export function buildRoot(
  rootAttribute: string,
  attributes: Record<string, string>,
  jsonScript?: { id: string; payload: object },
): HTMLDivElement {
  const root = document.createElement("div");
  root.setAttribute(rootAttribute, "");
  for (const [key, value] of Object.entries(attributes)) {
    root.setAttribute(key, value);
  }
  if (jsonScript) {
    const script = document.createElement("script");
    script.type = "application/json";
    script.id = jsonScript.id;
    script.textContent = JSON.stringify(jsonScript.payload);
    root.appendChild(script);
  }
  document.body.appendChild(root);
  return root;
}

/** The local-time label the UI shows for an ISO timestamp, computed independently of the code under test. */
export function expectedLocalTimestamp(value: string): string {
  const parsed = new Date(value);
  const year = String(parsed.getFullYear());
  const month = String(parsed.getMonth() + 1).padStart(2, "0");
  const day = String(parsed.getDate()).padStart(2, "0");
  const hour = String(parsed.getHours()).padStart(2, "0");
  const minute = String(parsed.getMinutes()).padStart(2, "0");
  const timezoneOffsetMinutes = -parsed.getTimezoneOffset();
  const offsetSign = timezoneOffsetMinutes >= 0 ? "+" : "-";
  const absoluteOffsetMinutes = Math.abs(timezoneOffsetMinutes);
  const offsetHours = String(Math.floor(absoluteOffsetMinutes / 60)).padStart(2, "0");
  const offsetMinutes = String(absoluteOffsetMinutes % 60).padStart(2, "0");

  return `${year}-${month}-${day} ${hour}:${minute} UTC${offsetSign}${offsetHours}:${offsetMinutes}`;
}
