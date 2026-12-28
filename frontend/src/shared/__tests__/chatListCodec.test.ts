import { describe, expect, it } from "vitest";

import { parseChatLine, storeChatLine, type ChatDefaults } from "../chatListCodec";

const defaults: ChatDefaults = {
  mattermostServer: "chat.almalinux.org",
  mattermostTeam: "almalinux",
  ircServer: "irc.libera.chat",
  matrixServer: "matrix.org",
};

describe("chat channels", () => {
  it.each([
    ["mattermost://channels/atomicsig", { scheme: "mattermost", value: "~atomicsig" }],
    ["mattermost:/channels/legacy", { scheme: "mattermost", value: "~legacy" }],
    ["mattermost://other.example/team/channels/dev", { scheme: "mattermost", value: "~dev:other.example:team" }],
    ["irc://#infra", { scheme: "irc", value: "#infra" }],
    ["ircs://irc.oftc.net/#infra", { scheme: "irc", value: "#infra:irc.oftc.net" }],
    ["matrix:/#room", { scheme: "matrix", value: "#room" }],
    ["matrix://example.org/#room", { scheme: "matrix", value: "#room:example.org" }],
    ["~plain", { scheme: "mattermost", value: "~plain" }],
    ["#plain", { scheme: "irc", value: "#plain" }],
    ["irc://irc.oftc.net/infra", { scheme: "irc", value: "#infra:irc.oftc.net" }],
    ["irc:/#legacy", { scheme: "irc", value: "#legacy" }],
    ["irc:/legacy", { scheme: "irc", value: "#legacy" }],
    ["irc:#direct", { scheme: "irc", value: "#direct" }],
    ["irc:direct", { scheme: "irc", value: "#direct" }],
    ["matrix:", { scheme: "matrix", value: "" }],
    ["mattermost:channels/direct", { scheme: "mattermost", value: "~direct" }],
    ["matrix://[half", null],
  ])("shows %s as an editable row", (stored, row) => {
    expect(parseChatLine("channel", stored, defaults)).toEqual(row);
  });

  it.each([
    [{ scheme: "mattermost", value: "~sig-core" }, "mattermost://channels/sig-core"],
    [{ scheme: "irc", value: "~forced" }, "mattermost://channels/forced"],
    [{ scheme: "mattermost", value: "~dev:other.example:team" }, "mattermost://other.example/team/channels/dev"],
    [{ scheme: "mattermost", value: "~dev:chat.almalinux.org:almalinux" }, "mattermost://channels/dev"],
    [{ scheme: "irc", value: "#infra" }, "irc://#infra"],
    [{ scheme: "irc", value: "#infra:irc.oftc.net" }, "irc://irc.oftc.net/#infra"],
    [{ scheme: "irc", value: "#infra:irc.libera.chat" }, "irc://#infra"],
    [{ scheme: "matrix", value: "#room" }, "matrix:/#room"],
    [{ scheme: "matrix", value: "#room:example.org" }, "matrix://example.org/#room"],
    [{ scheme: "irc", value: "ircs://irc.oftc.net/#kept" }, "ircs://irc.oftc.net/#kept"],
    [{ scheme: "irc", value: "  " }, ""],
    [{ scheme: "matrix", value: "#room:matrix.org" }, "matrix:/#room"],
    // Incomplete input stays as typed, so the server's validation can say what is wrong with it.
    [{ scheme: "irc", value: "#infra:" }, "irc://#infra:"],
    [{ scheme: "mattermost", value: "~" }, ""],
  ] as const)("stores %o as %s", (row, stored) => {
    expect(storeChatLine("channel", row, defaults)).toBe(stored);
  });
});

describe("chat nicknames", () => {
  it.each([
    ["mattermost://alice", { scheme: "mattermost", value: "@alice" }],
    ["mattermost://other.example/team/bob", { scheme: "mattermost", value: "@bob:other.example:team" }],
    ["mattermost://chat.almalinux.org/almalinux/messages/@carl", { scheme: "mattermost", value: "@carl" }],
    ["irc://alice", { scheme: "irc", value: "alice" }],
    ["irc://irc.oftc.net/alice", { scheme: "irc", value: "alice:irc.oftc.net" }],
    ["matrix:/carol", { scheme: "matrix", value: "@carol" }],
    ["matrix://example.org/carol", { scheme: "matrix", value: "@carol:example.org" }],
    ["@dana:example.org", { scheme: "matrix", value: "@dana:example.org" }],
    ["erin:irc.oftc.net", { scheme: "irc", value: "erin:irc.oftc.net" }],
    ["frank@irc.oftc.net", { scheme: "irc", value: "frank:irc.oftc.net" }],
    ["plain", { scheme: "mattermost", value: "@plain" }],
    ["irc:legacy", { scheme: "irc", value: "legacy" }],
    ["irc://", null],
  ])("shows %s as an editable row", (stored, row) => {
    expect(parseChatLine("nickname", stored, defaults)).toEqual(row);
  });

  it.each([
    [{ scheme: "mattermost", value: "@alice" }, "mattermost://alice"],
    [{ scheme: "mattermost", value: "@bob:other.example:team" }, "mattermost://other.example/team/bob"],
    [{ scheme: "mattermost", value: "@bob:chat.almalinux.org:almalinux" }, "mattermost://bob"],
    [{ scheme: "mattermost", value: "@bob:other.example" }, "mattermost://bob:other.example"],
    [{ scheme: "irc", value: "alice" }, "irc://alice"],
    [{ scheme: "irc", value: "alice:irc.oftc.net" }, "irc://irc.oftc.net/alice"],
    [{ scheme: "irc", value: "alice@irc.libera.chat" }, "irc://alice"],
    [{ scheme: "matrix", value: "@carol" }, "matrix:/carol"],
    [{ scheme: "matrix", value: "@carol:example.org" }, "matrix://example.org/carol"],
    [{ scheme: "matrix", value: "carol:matrix.org" }, "matrix:/carol"],
    [{ scheme: "matrix", value: "carol:example.org" }, "matrix://example.org/carol"],
    [{ scheme: "irc", value: "" }, ""],
  ] as const)("stores %o as %s", (row, stored) => {
    expect(storeChatLine("nickname", row, defaults)).toBe(stored);
  });
});

it("skips blank stored lines", () => {
  expect(parseChatLine("channel", "  ", defaults)).toBeNull();
  expect(parseChatLine("nickname", "", defaults)).toBeNull();
});
