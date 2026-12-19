// The stored chat nickname/channel formats (one URL-ish line per entry) and the short forms the list
// editor shows: "@nick", "@nick:server:team" (Mattermost), "nick:server" (IRC), "#room:server" (Matrix),
// "~channel", "#channel:server". Defaults are left out of what the editor shows and of what it stores.
import type { ChatKind } from "./chatLinks";

export type ChatScheme = "mattermost" | "irc" | "matrix";

export interface ChatDefaults {
  mattermostServer: string;
  mattermostTeam: string;
  ircServer: string;
  matrixServer: string;
}

export interface ChatRow {
  scheme: ChatScheme;
  value: string;
}

// Lines starting with one of these are already in the stored form.
export const STORED_PREFIX: Record<ChatKind, RegExp> = {
  nickname: /^(mattermost|irc|matrix):/i,
  channel: /^(mattermost|irc|ircs|matrix):/i,
};

/** `[before, after]` around the last `separator`. */
function splitLast(text: string, separator: string): [string, string] {
  const index = text.lastIndexOf(separator);
  return [text.slice(0, index), text.slice(index + separator.length)];
}

function showMattermost(name: string, server: string, team: string, defaults: ChatDefaults): string {
  const effectiveServer = server || defaults.mattermostServer;
  const effectiveTeam = team || (effectiveServer === defaults.mattermostServer ? defaults.mattermostTeam : "");
  if (!effectiveServer || !effectiveTeam) {
    return name;
  }
  const isDefault = effectiveServer === defaults.mattermostServer && effectiveTeam === defaults.mattermostTeam;
  return isDefault ? name : `${name}:${effectiveServer}:${effectiveTeam}`;
}

/** `name:server` unless the server is the network's default. */
function withServer(name: string, server: string, defaultServer: string): string {
  return server && defaultServer && server !== defaultServer ? `${name}:${server}` : name;
}

function parseNickname(raw: string, defaults: ChatDefaults): ChatRow | null {
  let scheme: ChatScheme = "mattermost";
  let nick = raw;
  let server = "";

  const prefix = raw.match(STORED_PREFIX.nickname);
  if (prefix) {
    scheme = prefix[1].toLowerCase() as ChatScheme;
    const rest = raw.slice(prefix[0].length);
    if (rest.startsWith("//")) {
      const authorityAndPath = rest.slice(2);
      const slash = authorityAndPath.indexOf("/");
      // The default form mattermost://<nick> has no path: its authority is the nick.
      [server, nick] = slash >= 0 ? [authorityAndPath.slice(0, slash), authorityAndPath.slice(slash + 1)] : ["", authorityAndPath];
    } else {
      nick = rest.startsWith("/") ? rest.slice(1) : rest;
    }
  } else if (raw.startsWith("@") && raw.includes(":")) {
    scheme = "matrix";
    [nick, server] = splitLast(raw.slice(1), ":");
  } else if (raw.includes(":")) {
    scheme = "irc";
    [nick, server] = splitLast(raw, ":");
  } else if (raw.includes("@")) {
    scheme = "irc";
    [nick, server] = splitLast(raw, "@");
  }

  nick = nick.trim().replace(/^@/, "");
  server = server.trim();
  if (!nick && !server) {
    return null;
  }

  if (scheme === "mattermost") {
    // mattermost://server/team/nick, or the profile URL form mattermost://server/team/messages/@nick.
    let team = "";
    const pathParts = nick.split("/").filter(Boolean);
    if (pathParts.length >= 2) {
      team = pathParts[0];
      nick = pathParts.length >= 3 && pathParts[1] === "messages" && pathParts[2].startsWith("@")
        ? pathParts[2].replace(/^@/, "")
        : pathParts[1];
    }
    return { scheme, value: showMattermost(`@${nick.replace(/^@/, "")}`, server, team, defaults) };
  }
  if (scheme === "matrix") {
    return { scheme, value: withServer(`@${nick}`, server, defaults.matrixServer) };
  }
  const nonDefaultServer = server && defaults.ircServer && server !== defaults.ircServer;
  return { scheme, value: nonDefaultServer ? (nick ? `${nick}:${server}` : server) : nick };
}

function parseChannel(raw: string, defaults: ChatDefaults): ChatRow | null {
  const prefix = raw.match(STORED_PREFIX.channel);
  if (!prefix) {
    return { scheme: raw.startsWith("~") ? "mattermost" : "irc", value: raw };
  }

  const scheme: ChatScheme = prefix[1].toLowerCase() === "ircs" ? "irc" : prefix[1].toLowerCase() as ChatScheme;
  const rest = raw.slice(prefix[0].length);
  if (rest.startsWith("//")) {
    let parsed: URL;
    try {
      // A #channel after the authority lands in the fragment.
      parsed = new URL(`scheme:${rest}`);
    } catch {
      return null;
    }
    const server = parsed.host;
    const path = parsed.pathname.replace(/^\//, "");
    const fragment = parsed.hash.replace(/^#/, "");

    if (scheme === "mattermost") {
      // mattermost://channels/<channel> is the stored default form.
      const usesDefaultPath = server === "channels";
      const pathParts = path.split("/").filter(Boolean);
      let team = "";
      let channel = "";
      if (pathParts.length >= 3 && pathParts[1] === "channels") {
        [team, , channel] = pathParts;
      } else if (pathParts.length >= 2 && pathParts[0] === "channels") {
        channel = pathParts[1];
      } else if (usesDefaultPath && pathParts.length >= 1) {
        channel = pathParts[0];
      }
      const effectiveServer = usesDefaultPath ? defaults.mattermostServer : server;
      return { scheme, value: showMattermost(`~${channel.replace(/^~/, "")}`, effectiveServer, team, defaults) };
    }

    const channel = fragment ? `#${fragment}` : path && !path.startsWith("#") ? `#${path}` : path;
    const defaultServer = scheme === "matrix" ? defaults.matrixServer : defaults.ircServer;
    return { scheme, value: withServer(channel, server, defaultServer) };
  }

  if (rest.startsWith("/")) {
    // Legacy single-slash forms: irc:/#chan, matrix:/#chan, mattermost:/channels/chan.
    const value = rest.slice(1);
    if (scheme === "mattermost") {
      const parts = value.split("/").filter(Boolean);
      return { scheme, value: `~${parts.length >= 2 && parts[0] === "channels" ? parts[1] : ""}` };
    }
    return { scheme, value: value && !value.startsWith("#") ? `#${value}` : value };
  }

  return { scheme, value: raw };
}

/** The editor row for one stored line; null for blank lines and unparseable URLs. */
export function parseChatLine(kind: ChatKind, line: string, defaults: ChatDefaults): ChatRow | null {
  const raw = line.trim();
  if (!raw) {
    return null;
  }
  return kind === "nickname" ? parseNickname(raw, defaults) : parseChannel(raw, defaults);
}

function storeNickname(scheme: ChatScheme, raw: string, defaults: ChatDefaults): string {
  if (scheme === "matrix") {
    if (raw.startsWith("@") && raw.includes(":")) {
      const [nick, server] = splitLast(raw.slice(1), ":").map((part) => part.trim());
      if (nick && server) {
        return `matrix://${server}/${nick}`;
      }
    }
    if (raw.includes(":")) {
      const [nickPart, serverPart] = splitLast(raw, ":");
      const nick = nickPart.trim().replace(/^@/, "");
      const server = serverPart.trim();
      if (nick && server) {
        return server === defaults.matrixServer ? `matrix:/${nick}` : `matrix://${server}/${nick}`;
      }
    }
    return `matrix:/${raw.replace(/^@/, "")}`;
  }

  if (scheme === "mattermost") {
    const cleaned = raw.replace(/^@/, "").trim();
    const parts = cleaned.split(":").filter(Boolean);
    if ((cleaned.match(/:/g) ?? []).length >= 2 && parts.length >= 3) {
      const [nick, server, team] = [parts[0], parts.slice(1, -1).join(":"), parts.at(-1) ?? ""];
      if (nick && server && team) {
        const isDefault = server === defaults.mattermostServer && team === defaults.mattermostTeam;
        return isDefault ? `mattermost://${nick}` : `mattermost://${server}/${team}/${nick}`;
      }
    }
    // @nick:server without a team stays literal, so the server's validation can explain what is missing.
    return `mattermost://${cleaned}`;
  }

  for (const separator of [":", "@"]) {
    if (raw.includes(separator)) {
      const [nick, server] = splitLast(raw, separator).map((part) => part.trim());
      if (nick && server) {
        return server === defaults.ircServer ? `irc://${nick}` : `irc://${server}/${nick}`;
      }
    }
  }
  return `irc://${raw}`;
}

function storeChannel(scheme: ChatScheme, raw: string, defaults: ChatDefaults): string {
  if (scheme === "mattermost" || raw.startsWith("~")) {
    const cleaned = raw.replace(/^~/, "").trim();
    const parts = cleaned.split(":").filter(Boolean);
    if ((cleaned.match(/:/g) ?? []).length >= 2 && parts.length >= 3) {
      const [channel, server, team] = [parts[0], parts.slice(1, -1).join(":"), parts.at(-1) ?? ""];
      if (channel && server && team) {
        const isDefault = server === defaults.mattermostServer && team === defaults.mattermostTeam;
        return isDefault ? `mattermost://channels/${channel}` : `mattermost://${server}/${team}/channels/${channel}`;
      }
    }
    return cleaned ? `mattermost://channels/${cleaned}` : "";
  }

  const defaultServer = scheme === "matrix" ? defaults.matrixServer : defaults.ircServer;
  if (raw.includes(":")) {
    const [channel, server] = splitLast(raw, ":").map((part) => part.trim());
    if (channel && server) {
      return server === defaultServer ? `${scheme}:${scheme === "matrix" ? "/" : "//"}${channel}` : `${scheme}://${server}/${channel}`;
    }
  }
  return scheme === "matrix" ? `matrix:/${raw}` : `irc://${raw}`;
}

/** The stored line for one editor row; empty for a blank row. Already-stored URLs are kept as typed. */
export function storeChatLine(kind: ChatKind, row: ChatRow, defaults: ChatDefaults): string {
  const raw = row.value.trim();
  if (!raw) {
    return "";
  }
  if (STORED_PREFIX[kind].test(raw)) {
    return raw;
  }
  return kind === "nickname" ? storeNickname(row.scheme, raw, defaults) : storeChannel(row.scheme, raw, defaults);
}
