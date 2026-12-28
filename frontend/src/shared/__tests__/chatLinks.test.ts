import { describe, expect, it } from "vitest";

import parityCases from "./fixtures/chatLinkParityCases.json";
import { buildChatLink, type ChatKind } from "../chatLinks";

type ChatLinkExpectation = {
  href: string;
  title: string;
  display: string;
  external: boolean;
};

describe("buildChatLink", () => {
  for (const testCase of parityCases.cases) {
    it(`matches the shared parity fixture for ${testCase.id}`, () => {
      const link = buildChatLink(testCase.raw, {
        kind: testCase.kind as ChatKind,
        config: parityCases.config,
      });

      if (testCase.expected === null) {
        expect(link).toBeNull();
        return;
      }

      expect(link).toEqual(testCase.expected as ChatLinkExpectation);
    });
  }

  // What people can have in their profile or a group can have in FreeIPA is shown as text, never
  // made into a link, unless every part of it is a valid name.
  it.each<[ChatKind, string]>([
    ["nickname", "   "],
    ["channel", "   "],
    ["nickname", "irc://"],
    ["channel", "matrix://[half"],
    ["channel", "matrix:"],
    ["nickname", "matrix://[half/alice"],
    ["nickname", "alice:bad_server!"],
    ["nickname", "irc://9lives"],
    ["nickname", "matrix://not!valid"],
    ["nickname", "mattermost://_alice"],
    ["nickname", "mattermost://chat.almalinux.org/bad!team/alice"],
    ["channel", "#two,channels"],
    ["channel", "#room:bad_server!"],
    ["channel", "matrix://#no!pe"],
    ["channel", "mattermost://channels/-dash"],
    ["channel", "~dev:bad_server!:team"],
    ["channel", "~dev:chat.almalinux.org:bad!team"],
  ])("makes no link of the %s '%s'", (kind, raw) => {
    expect(buildChatLink(raw, { kind, config: parityCases.config })).toBeNull();
  });

  const shortForms: Array<[ChatKind, string, { href: string; display: string }]> = [
    ["nickname", "alice:irc.oftc.net", { href: "irc://irc.oftc.net/alice,isnick", display: "alice:irc.oftc.net" }],
    ["nickname", "alice@irc.oftc.net", { href: "irc://irc.oftc.net/alice,isnick", display: "alice:irc.oftc.net" }],
    ["nickname", "mattermost://bob:chat.almalinux.org", { href: "https://chat.almalinux.org/almalinux/messages/@bob", display: "@bob" }],
    // Without slashes only someone writing to FreeIPA directly can have stored them.
    ["channel", "irc:#infra", { href: "ircs://irc.libera.chat/#infra", display: "#infra" }],
    ["channel", "irc:infra", { href: "ircs://irc.libera.chat/#infra", display: "#infra" }],
    ["channel", "#infra:irc.oftc.net", { href: "ircs://irc.oftc.net/#infra", display: "#infra:irc.oftc.net" }],
    ["channel", "~dev", { href: "https://chat.almalinux.org/almalinux/channels/dev", display: "~dev" }],
    ["channel", "~dev:chat.almalinux.org", { href: "https://chat.almalinux.org/almalinux/channels/dev", display: "~dev" }],
    ["channel", "~dev:chat.example.org:teamx", { href: "https://chat.example.org/teamx/channels/dev", display: "~dev:chat.example.org:teamx" }],
    ["channel", "matrix://example.org/#room", {
      href: "https://matrix.to/#/#room:example.org?web-instance[element.io]=app.element.io",
      display: "#room:example.org",
    }],
  ];
  it.each(shortForms)("links the %s %s", (kind, raw, expected) => {
    expect(buildChatLink(raw, { kind, config: parityCases.config })).toMatchObject(expected);
  });

  it("links Matrix names without a query when no matrix.to arguments are set", () => {
    const config = { ...parityCases.config, matrixToArgs: "" };

    expect(buildChatLink("matrix://alice", { kind: "nickname", config })?.href).toBe("https://matrix.to/#/@alice:matrix.org");
  });

  // The forms chatnicknames.py stores: without a server the authority is the nick (or channel).
  const storedForms: Array<[ChatKind, string, { href: string; display: string }]> = [
    ["nickname", "irc://nick", { href: "irc://irc.libera.chat/nick,isnick", display: "nick" }],
    ["nickname", "irc://irc.example.org/nick", { href: "irc://irc.example.org/nick,isnick", display: "nick:irc.example.org" }],
    ["nickname", "matrix://nick", { href: "https://matrix.to/#/@nick:matrix.org?web-instance[element.io]=app.element.io", display: "@nick" }],
    ["nickname", "mattermost://chat.example.org/teamx/nick", { href: "https://chat.example.org/teamx/messages/@nick", display: "@nick:chat.example.org:teamx" }],
    ["channel", "irc://irc.example.org/#infra", { href: "ircs://irc.example.org/#infra", display: "#infra:irc.example.org" }],
    ["channel", "matrix://#room", { href: "https://matrix.to/#/#room:matrix.org?web-instance[element.io]=app.element.io", display: "#room" }],
    ["channel", "mattermost://chat.example.org/teamx/channels/chan", { href: "https://chat.example.org/teamx/channels/chan", display: "~chan:chat.example.org:teamx" }],
  ];
  for (const [kind, raw, expected] of storedForms) {
    it(`links the stored ${kind} ${raw}`, () => {
      const link = buildChatLink(raw, { kind, config: parityCases.config });

      expect(link).toMatchObject(expected);
    });
  }
});