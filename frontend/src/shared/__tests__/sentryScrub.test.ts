import { describe, expect, it } from "vitest";

import urlSecretFixtures from "../../../../astra_app/core/tests/data/url_secret_redaction.json";
import { scrubSentryEvent } from "../sentryScrub";

describe("scrubSentryEvent", () => {
  // Same fixtures as core.tests.test_url_secret_redaction: the browser and server rules must agree.
  it.each(urlSecretFixtures.cases)("redacts like the server: $name", ({ input, expected }) => {
    expect(scrubSentryEvent(input)).toBe(expected);
  });

  it("redacts secrets wherever a URL appears in the event", () => {
    const event = {
      transaction: "/organizations/claim/CLAIM-SECRET/",
      tags: { thin_shell_path: "/organizations/claim/CLAIM-SECRET/" },
      request: {
        url: "https://x.example/elections/1/vote/#credential=CRED-SECRET",
        headers: { Referer: "https://x.example/login/?invite=INVITE-SECRET" },
      },
      urls: ["https://x.example/password-reset/confirm/?token=TOKEN-SECRET"],
      breadcrumbs: [
        { category: "fetch", data: { url: "/api/v1/elections/ballot/verify/?receipt=RECEIPT-SECRET&x=1" } },
        { category: "navigation", data: { from: "/a/?invite=INVITE-SECRET", to: "/b/?token=TOKEN-SECRET#frag" } },
      ],
      spans: [{ description: "GET /api/v1/verify/?receipt=RECEIPT-SECRET", data: { "http.query": "receipt=RECEIPT-SECRET" } }],
    };

    const scrubbed = JSON.stringify(scrubSentryEvent(event));

    expect(scrubbed).not.toMatch(/SECRET/);
    expect(scrubbed).toContain("/api/v1/elections/ballot/verify/?receipt=[redacted]&x=1");
    expect(scrubbed).toContain("/b/?token=[redacted]#frag");
    expect(scrubbed).toContain('"http.query":"receipt=[redacted]"');
  });

  // The SDK describes a clicked or measured element by these attributes, which on the ballot name the
  // candidate being ranked: a trail of clicks would spell out the ranking.
  it("drops the names that element descriptions carry", () => {
    const event = {
      breadcrumbs: [
        { category: "ui.click", message: 'div.d-flex > button.btn[aria-label="Add Bob (bob) to ranking"][type="button"]' },
        { category: "ui.click", message: 'div > img.rounded[title="Bob"][alt="Avatar of Bob"]' },
      ],
      // Cut short by the SDK.
      spans: [{ name: 'button.btn[aria-label="Move Bob (b' }],
    };

    const scrubbed = scrubSentryEvent(event);

    expect(JSON.stringify(scrubbed)).not.toContain("Bob");
    expect(scrubbed.breadcrumbs[0].message).toBe('div.d-flex > button.btn[aria-label][type="button"]');
    expect(scrubbed.spans[0].name).toBe("button.btn[aria-label]");
  });

  it("passes SDK objects through untouched", () => {
    // Transaction events carry the SDK's live Scope objects, whose client graph is cyclic.
    class SdkScope {
      client = { scope: this };
    }
    const scope = new SdkScope();
    const event = {
      transaction: "/organizations/claim/CLAIM-SECRET/",
      sdkProcessingMetadata: { capturedSpanScope: scope },
    };

    const scrubbed = scrubSentryEvent(event);

    expect(scrubbed.transaction).toBe("/organizations/claim/[redacted]/");
    expect(scrubbed.sdkProcessingMetadata.capturedSpanScope).toBe(scope);
  });
});
