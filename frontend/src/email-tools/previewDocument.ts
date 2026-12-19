// The documents shown in the compose card's preview iframes. The iframes are sandboxed without
// scripts, so the operator-authored HTML the server renders can't touch the page.
import { escapeHtml } from "../shared/html";

const HEAD_START = '<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">';
// The same system font stack as the style book's debug/email preview rule.
const BASE_STYLE = 'html,body{margin:0;padding:0;background:#fff;}body{padding:8px;font-family:system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;font-size:14px;line-height:1.35;}';

export const NO_PREVIEW_HTML = '<span class="text-muted">No preview yet.</span>';
export const PREVIEW_UNAVAILABLE_HTML = '<span class="text-muted">Preview unavailable.</span>';

export function htmlPreviewDocument(html: string): string {
  // A complete document is shown as it is; wrapping it would nest <html> and <body>.
  if (/<\s*(?:html|body)[\s>]/i.test(html)) {
    return html;
  }
  // `<base target>` keeps links from navigating inside the iframe.
  return `${HEAD_START}<base target="_blank"><style>${BASE_STYLE}</style></head><body>${html || NO_PREVIEW_HTML}</body></html>`;
}

/** The text body is shown literally: markup in it is not interpreted. */
export function textPreviewDocument(text: string): string {
  const body = text ? `<pre>${escapeHtml(text)}</pre>` : NO_PREVIEW_HTML;
  return `${HEAD_START}<style>${BASE_STYLE}pre{margin:0;white-space:pre-wrap;font-family:inherit;}</style></head><body>${body}</body></html>`;
}
