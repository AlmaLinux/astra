/** Parses the JSON a Django template embedded in a `<script>` tag, or returns null when it is absent or empty. */
export function readJsonScript<T>(root: ParentNode, selector: string): T | null {
  const text = root.querySelector<HTMLScriptElement>(selector)?.textContent;
  return text ? (JSON.parse(text) as T) : null;
}
