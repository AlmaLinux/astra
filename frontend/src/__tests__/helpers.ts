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
