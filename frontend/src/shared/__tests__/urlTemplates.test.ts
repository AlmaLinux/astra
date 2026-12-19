import { describe, expect, it } from "vitest";

import {
  electionAlgorithmUrl,
  electionDetailUrl,
  groupDetailUrl,
  membershipRequestDetailUrl,
  organizationDetailUrl,
  siteLogoUrl,
  userProfileUrl,
} from "../urlTemplates";

describe("site URL templates", () => {
  it("fills base.html's templates, encoding the values", () => {
    expect(userProfileUrl("a b/c")).toBe("/user/a%20b%2Fc/");
    expect(organizationDetailUrl(7)).toBe("/organization/7/");
    expect(membershipRequestDetailUrl(12)).toBe("/membership/request/12/");
    expect(groupDetailUrl("infra")).toBe("/group/infra/");
    expect(electionDetailUrl(3)).toBe("/elections/3/");
    expect(electionAlgorithmUrl("1.0")).toBe("/elections/algorithm/1.0/");
    expect(siteLogoUrl()).toBe("/static/core/images/almalinux-logo.svg");
  });

  it("fails loudly when the page has no site URL templates", () => {
    document.getElementById("site-url-templates")?.remove();

    expect(() => userProfileUrl("alice")).toThrow("site-url-templates");
  });
});
