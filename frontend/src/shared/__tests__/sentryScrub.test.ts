import { describe, expect, it } from "vitest";

import { scrubSentryEvent } from "../sentryScrub";

describe("scrubSentryEvent", () => {
  it("redacts receipt, token and invite values wherever a URL appears in the event", () => {
    const event = {
      request: { url: "https://x.example/elections/ballot/verify/?receipt=RECEIPT-SECRET" },
      breadcrumbs: [
        { category: "fetch", data: { url: "/api/v1/elections/ballot/verify/?receipt=RECEIPT-SECRET&x=1" } },
        { category: "navigation", data: { from: "/a/?invite=INVITE-SECRET", to: "/b/?token=TOKEN-SECRET#frag" } },
      ],
      spans: [{ description: "GET /api/v1/verify/?receipt=RECEIPT-SECRET", data: { "http.query": "receipt=RECEIPT-SECRET" } }],
    };

    const scrubbed = JSON.stringify(scrubSentryEvent(event));

    expect(scrubbed).not.toMatch(/RECEIPT-SECRET|INVITE-SECRET|TOKEN-SECRET/);
    expect(scrubbed).toContain("/api/v1/elections/ballot/verify/?receipt=[redacted]&x=1");
    expect(scrubbed).toContain("/b/?token=[redacted]#frag");
    expect(scrubbed).toContain('"http.query":"receipt=[redacted]"');
  });

  it("leaves unrelated strings alone", () => {
    const event = { message: "tokenizer failed", request: { url: "https://x.example/groups/?q=invited" } };

    expect(scrubSentryEvent(event)).toEqual(event);
  });
});
