import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import ElectionAlgorithmPage from "../ElectionAlgorithmPage.vue";
import type { ElectionAlgorithmBootstrap } from "../types";

const NAMES: Record<string, string> = {
  "1.0": "Meek STV (High-Precision Variant)",
  "2.0": "Meek STV (PR Foundation reference rule, with exclusion groups)",
};

function bootstrapFor(version: string): ElectionAlgorithmBootstrap {
  return {
    version,
    name: NAMES[version],
    verifyTallyUrl: "/static/verify-tally.py",
    versions: ["1.0", "2.0"],
    sourceUrl: "https://github.com/AlmaLinux/astra/blob/abc123/",
    verifyBallotHashUrl: "/static/verify-ballot-hash.py",
    verifyBallotChainUrl: "/static/verify-ballot-chain.py",
    verifyAuditLogUrl: "/static/verify-audit-log.py",
  };
}

describe("ElectionAlgorithmPage", () => {
  it("renders the rules of version 2.0 and links the other version", () => {
    const wrapper = mount(ElectionAlgorithmPage, { props: { bootstrap: bootstrapFor("2.0") } });

    expect(wrapper.find('[data-election-algorithm-version-content="2.0"]').exists()).toBe(true);
    expect(wrapper.find('[data-election-algorithm-version-content="1.0"]').exists()).toBe(false);
    expect(wrapper.find(".card-title").text()).toBe(`${NAMES["2.0"]}, version 2.0`);
    expect(wrapper.find("[data-election-algorithm-version-notice]").text()).not.toContain("no longer used for new elections");
    expect(wrapper.find('[data-election-algorithm-version-notice] a[href="/elections/algorithm/1.0/"]').exists()).toBe(true);
    expect(wrapper.text()).not.toContain("—");
  });

  it("renders the rules of version 1.0 as retired, with a link to the current one", () => {
    const wrapper = mount(ElectionAlgorithmPage, { props: { bootstrap: bootstrapFor("1.0") } });

    expect(wrapper.find('[data-election-algorithm-version-content="1.0"]').exists()).toBe(true);
    expect(wrapper.find('[data-election-algorithm-version-content="2.0"]').exists()).toBe(false);
    expect(wrapper.find(".card-title").text()).toBe(`${NAMES["1.0"]}, version 1.0`);
    expect(wrapper.find("[data-election-algorithm-version-notice]").text()).toContain("no longer used for new elections");
    expect(wrapper.find('[data-election-algorithm-version-notice] a[href="/elections/algorithm/2.0/"]').exists()).toBe(true);
    expect(wrapper.text()).not.toContain("—");
  });

  it.each(["1.0", "2.0"])("links each script in the repository at the deployed commit and as a local download (%s)", (version) => {
    const wrapper = mount(ElectionAlgorithmPage, { props: { bootstrap: bootstrapFor(version) } });

    for (const script of ["verify-ballot-hash.py", "verify-ballot-chain.py", "verify-audit-log.py", "verify-tally.py"]) {
      expect(
        wrapper.find(`a[href="https://github.com/AlmaLinux/astra/blob/abc123/astra_app/core/static/${script}"]`).exists(),
      ).toBe(true);
      expect(wrapper.find(`a[href="/static/${script}"]`).exists()).toBe(true);
    }
  });
});
