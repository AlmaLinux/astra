// HTML -> plain text for the compose card's "copy HTML to text" button.
// Mirrors `text_from_html()` in astra_app/core/migration_helpers/email_template_text.py, which a
// migration uses; keep the two in step (core/tests/test_email_template_text_from_html.py and
// __tests__/htmlToPlainText.test.ts share their cases).

const ELEMENT_NODE = 1;
const TEXT_NODE = 3;
// PRE is a block here (the old script rendered it inline and collapsed its whitespace, unlike the Python mirror).
const BLOCK_TAGS = new Set(["P", "DIV", "UL", "OL", "LI", "BLOCKQUOTE", "HR", "PRE"]);

function normalizeText(text: string): string {
  return text.replace(/\r\n?/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
}

function collapseWhitespace(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

// Edge whitespace survives as one space so formatting markers don't glue to the neighbouring
// words: "election: <strong>X</strong>" becomes "election: **X**".
function renderTextNode(value: string): string {
  const core = collapseWhitespace(value);
  if (!core) {
    return value ? " " : "";
  }
  return `${/^\s/.test(value) ? " " : ""}${core}${/\s$/.test(value) ? " " : ""}`;
}

function renderInline(node: Node): string {
  if (node.nodeType === TEXT_NODE) {
    return renderTextNode(node.nodeValue ?? "");
  }
  if (node.nodeType !== ELEMENT_NODE) {
    return "";
  }
  const element = node as Element;
  const tag = element.tagName.toUpperCase();
  if (tag === "BR") {
    return "\n";
  }
  if (tag === "IMG") {
    return "";
  }
  const inner = Array.from(element.childNodes, renderInline).join("");
  switch (tag) {
    case "B":
    case "STRONG":
      return inner ? `**${inner}**` : "";
    case "I":
    case "EM":
      return inner ? `*${inner}*` : "";
    case "U":
      return inner ? `_${inner}_` : "";
    case "A": {
      const href = (element.getAttribute("href") ?? "").trim();
      if (!href) {
        return inner;
      }
      return !inner || inner === href ? href : `[${inner}](${href})`;
    }
    default:
      return inner;
  }
}

function prefixLines(text: string, prefix: string): string {
  return text.split("\n").map((line) => {
    const trimmed = line.replace(/\s+$/, "");
    return trimmed ? `${prefix}${trimmed}` : "";
  }).join("\n");
}

function renderBlockChildren(node: Node): string {
  const parts: string[] = [];
  for (const child of node.childNodes) {
    // Whitespace between blocks is only HTML indentation.
    if (child.nodeType === TEXT_NODE && /^\s*$/.test(child.nodeValue ?? "")) {
      continue;
    }
    const tag = child.nodeType === ELEMENT_NODE ? (child as Element).tagName.toUpperCase() : "";
    parts.push(BLOCK_TAGS.has(tag) || /^H[1-6]$/.test(tag) ? renderBlock(child) : renderInline(child));
  }
  return parts.join("");
}

function renderBlock(node: Node): string {
  if (node.nodeType === TEXT_NODE) {
    return collapseWhitespace(node.nodeValue ?? "");
  }
  if (node.nodeType !== ELEMENT_NODE) {
    return "";
  }
  const tag = (node as Element).tagName.toUpperCase();
  if (tag === "BR") {
    return "\n";
  }
  if (tag === "HR") {
    return "\n\n---\n";
  }
  if (/^H[1-6]$/.test(tag)) {
    return `${"#".repeat(Number(tag[1]))} ${collapseWhitespace(renderInline(node))}\n\n`;
  }
  if (tag === "BLOCKQUOTE") {
    const quoted = normalizeText(renderBlockChildren(node));
    return quoted ? `${prefixLines(quoted, "> ")}\n\n` : "";
  }
  if (tag === "LI") {
    const item = collapseWhitespace(renderInline(node));
    return item ? `- ${item}\n` : "";
  }
  if (tag === "UL" || tag === "OL") {
    const items = Array.from(node.childNodes, renderBlock).join("");
    return items ? `${items}\n` : "";
  }
  if (tag === "P" || tag === "DIV") {
    const paragraph = collapseWhitespace(renderInline(node));
    return paragraph ? `${paragraph}\n\n\n` : "";
  }
  if (tag === "PRE" || tag === "CODE") {
    const code = (node.textContent ?? "").replace(/\r\n?/g, "\n").trim();
    return code ? `${code}\n\n` : "";
  }
  return renderBlockChildren(node);
}

export function htmlToPlainText(html: string): string {
  // Operators write the signature as emphasised text; a plain-text part wants the conventional "-- ".
  const source = html
    .replace(/<p>\s*<em>\s*The AlmaLinux Team\s*<\/em>\s*<\/p>/gi, "\n<p>-- The AlmaLinux Team</p>")
    // Layout inheritance tags only make sense in HTML; the plain-text part has no layout.
    .replace(/{%-?\s*(?:extends|block|endblock)\b.*?-?%}/g, "");
  // Django template syntax stays literal text, so copied templates keep their control flow.
  return normalizeText(renderBlock(new DOMParser().parseFromString(source, "text/html").body));
}
