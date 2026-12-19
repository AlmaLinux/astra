import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import ElectionAlgorithmPage from "../ElectionAlgorithmPage.vue";
import type { ElectionAlgorithmBootstrap } from "../types";

const bootstrap: ElectionAlgorithmBootstrap = {
  runbookUrl: "https://example.com/runbook",
  verifyBallotHashUrl: "/static/verify-ballot-hash.py",
  verifyBallotChainUrl: "/static/verify-ballot-chain.py",
  verifyAuditLogUrl: "/static/verify-audit-log.py",
};

describe("ElectionAlgorithmPage brand copy", () => {
  it("uses brand-compliant punctuation in the verification tools list", () => {
    const wrapper = mount(ElectionAlgorithmPage, {
      props: { bootstrap },
    });

    const copy = wrapper.text();

    expect(copy).not.toContain("—");
    expect(copy).toContain("verify-ballot-hash.py: Check that your receipt details are consistent");
    expect(copy).toContain("verify-ballot-chain.py: Verify the ballot chain against the attested start and close");
    expect(copy).toContain("verify-audit-log.py: Verify Rekor transparency log attestations in the public audit log");
  });
});