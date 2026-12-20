import { afterEach, describe, expect, it } from "vitest";

import { mountElectionAlgorithmPage } from "../../entrypoints/electionAlgorithm";
import { buildRoot } from "../../__tests__/helpers";

describe("mountElectionAlgorithmPage", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("mounts when required bootstrap data exists", () => {
    const root = buildRoot("data-election-algorithm-root", {
      "data-election-algorithm-version": "2.0",
      "data-election-algorithm-name": "Meek STV (PR Foundation reference rule, with exclusion groups)",
      "data-election-algorithm-versions": "1.0,2.0",
      "data-election-algorithm-verify-tally-url": "/static/verify-tally.py",
      "data-election-algorithm-source-url": "https://github.com/AlmaLinux/astra/blob/abc123/",
      "data-election-algorithm-verify-ballot-hash-url": "/static/verify-ballot-hash.py",
      "data-election-algorithm-verify-ballot-chain-url": "/static/verify-ballot-chain.py",
      "data-election-algorithm-verify-audit-log-url": "/static/verify-audit-log.py",
    });

    const app = mountElectionAlgorithmPage(root);

    expect(app).not.toBeNull();
    expect(root.querySelector("[data-election-algorithm-vue-root]")).not.toBeNull();
  });

  it("does not mount when required bootstrap data is missing", () => {
    const root = buildRoot("data-election-algorithm-root", {});

    const app = mountElectionAlgorithmPage(root);

    expect(app).toBeNull();
    expect(root.innerHTML).toBe("");
  });
});