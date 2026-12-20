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

  // The forms chatnicknames.py stores: without a server the authority is the nick (or channel).
  const storedForms: Array<[ChatKind, string, { href: string; display: string }]> = [
    ["nickname", "irc://nick", { href: "irc://irc.libera.chat/nick,isnick", display: "nick" }],
    ["nickname", "irc://irc.example.org/nick", { href: "irc://irc.example.org/nick,isnick", display: "nick:irc.example.org" }],
    ["nickname", "matrix://nick", { href: "https://matrix.to/#/@nick:matrix.org?web-instance[element.io]=app.element.io", display: "@nick" }],
    ["nickname", "mattermost://nick", { href: "https://chat.almalinux.org/almalinux/messages/@nick", display: "@nick" }],
    ["nickname", "mattermost://chat.example.org/teamx/nick", { href: "https://chat.example.org/teamx/messages/@nick", display: "@nick:chat.example.org:teamx" }],
    ["channel", "irc://irc.example.org/#infra", { href: "ircs://irc.example.org/#infra", display: "#infra:irc.example.org" }],
    ["channel", "irc://#infra", { href: "ircs://irc.libera.chat/#infra", display: "#infra" }],
    ["channel", "mattermost://channels/chan", { href: "https://chat.almalinux.org/almalinux/channels/chan", display: "~chan" }],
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