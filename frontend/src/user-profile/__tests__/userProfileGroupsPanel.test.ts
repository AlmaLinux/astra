import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import UserProfileGroupsPanel from "../UserProfileGroupsPanel.vue";
import type { UserProfileGroupsBootstrap } from "../types";

const bootstrap: UserProfileGroupsBootstrap = {
  username: "alice",
  groups: [{ cn: "infra", role: "member" }, { cn: "sig-core", role: "sponsor" }],
  agreements: ["Code of Conduct"],
  missing_agreements: [{ cn: "Export Policy", required_by: ["infra"] }],
  is_self: true,
};

function mountPanel(overrides: Partial<UserProfileGroupsBootstrap> = {}) {
  return mount(UserProfileGroupsPanel, {
    props: {
      bootstrap: { ...bootstrap, ...overrides },
      agreementsUrlTemplate: "/settings/?tab=agreements&agreement=__agreement_cn__",
      agreementDetailUrlTemplate: "/agreements/__agreement_cn__/",
      groupsUrl: "/groups/",
    },
  });
}

describe("UserProfileGroupsPanel", () => {
  it("titles the card and counts only the groups", () => {
    const wrapper = mountPanel();

    expect(wrapper.get(".card-title").text()).toBe("Groups");
    expect(wrapper.get(".card-header .badge").text()).toBe("2");
    expect(wrapper.text()).not.toContain("1 Signed Agreement");
  });

  it("lists missing agreements and groups above one line per signed agreement", () => {
    const wrapper = mountPanel({ agreements: ["Code of Conduct", "Export Terms"] });

    const rows = wrapper.findAll("li").map((row) => row.text());
    expect(rows).toHaveLength(5);
    expect(rows[0]).toContain("Export Policy");
    expect(rows[0]).toContain("Required for: infra");
    expect(rows[0]).toContain("Required");
    expect(rows[1]).toContain("infra");
    expect(rows[2]).toContain("sig-core");
    expect(rows[2]).toContain("Team Lead");
    const signed = wrapper
      .findAll(".card-footer li")
      .map((row) => [row.get("a").element.parentElement?.textContent, row.get(".badge").text()]);
    expect(signed).toEqual([
      ["Agreement: Code of Conduct", "Signed"],
      ["Agreement: Export Terms", "Signed"],
    ]);
    expect(wrapper.find('a[href="/group/infra/"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/settings/?tab=agreements&agreement=Export%20Policy"]').exists()).toBe(true);
  });

  it("links signed agreements to their document for any viewer", () => {
    const wrapper = mountPanel({ is_self: false });

    expect(wrapper.get('a[href="/agreements/Code%20of%20Conduct/"]').text()).toBe("Code of Conduct");
    expect(wrapper.text()).not.toContain("not in any group");
  });

  it("has no footer without signed agreements", () => {
    const wrapper = mountPanel({ agreements: [] });

    expect(wrapper.find(".card-footer").exists()).toBe(false);
    expect(wrapper.text()).not.toContain("Agreement:");
  });

  it("points you to the groups list when you are in none, keeping your agreements", () => {
    const wrapper = mountPanel({ groups: [], missing_agreements: [] });

    expect(wrapper.text()).toContain("You are not in any group yet.");
    expect(wrapper.get('a[href="/groups/"]').text()).toBe("Browse groups");
    expect(wrapper.get(".card-header .badge").text()).toBe("0");
    expect(wrapper.get(".card-footer").text()).toContain("Code of Conduct");
  });

  it("says someone else is in no group without sending you to the groups list", () => {
    const wrapper = mountPanel({ groups: [], agreements: [], missing_agreements: [], is_self: false });

    expect(wrapper.text()).toContain("alice is not in any group.");
    expect(wrapper.find('a[href="/groups/"]').exists()).toBe(false);
  });
});
