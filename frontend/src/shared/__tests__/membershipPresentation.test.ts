import { describe, expect, it } from "vitest";

import { committeeRequestStatusLabel, memberRequestStatusLabel, membershipTypeDescription } from "../membershipPresentation";

describe("request status labels", () => {
  it("tells the member a request the committee ignored is closed, and the committee that it is ignored", () => {
    expect(memberRequestStatusLabel("ignored")).toBe("Closed");
    expect(committeeRequestStatusLabel("ignored")).toBe("Ignored");
  });
});

describe("membershipTypeDescription", () => {
  it("appends the annual dues to the description for paid tiers", () => {
    expect(membershipTypeDescription({ description: "Platinum Sponsor Member", annual_dues_usd: 100000 })).toBe(
      "Platinum Sponsor Member (Annual dues: $100,000 USD)",
    );
  });

  it("shows only the description for tiers without dues", () => {
    expect(membershipTypeDescription({ description: "Individual member", annual_dues_usd: 0 })).toBe("Individual member");
    expect(membershipTypeDescription({ description: "", annual_dues_usd: 0 })).toBe("");
  });

  it("shows the dues alone when a paid tier has no description", () => {
    expect(membershipTypeDescription({ description: "", annual_dues_usd: 2500 })).toBe("Annual dues: $2,500 USD");
  });
});
