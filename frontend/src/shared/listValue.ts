// A multi-value field's stored text (one entry per line) as ListEditor's rows, and back.
import type { ChatKind } from "./chatLinks";
import { parseChatLine, storeChatLine, type ChatDefaults, type ChatRow } from "./chatListCodec";

export interface ListOptions {
  // Plain lists only: commas also separate entries (pasted URL lists).
  splitComma?: boolean;
  chat?: { kind: ChatKind; defaults: ChatDefaults };
}

/** The editor rows for a stored value; plain lists carry the default scheme, which they ignore. */
export function parseListValue(stored: string, { splitComma, chat }: ListOptions): ChatRow[] {
  const lines = stored.replaceAll("\r", "").split("\n");
  if (chat) {
    return lines.flatMap((line) => parseChatLine(chat.kind, line, chat.defaults) ?? []);
  }
  return lines
    .flatMap((line) => (splitComma ? line.split(",") : [line]))
    .map((entry) => entry.trim())
    .filter(Boolean)
    .map((value) => ({ scheme: "mattermost", value }));
}

export function formatListValue(rows: ChatRow[], { chat }: ListOptions): string {
  return rows
    .map((row) => (chat ? storeChatLine(chat.kind, row, chat.defaults) : row.value.replaceAll("\r", "").trim()))
    .filter(Boolean)
    .join("\n");
}
