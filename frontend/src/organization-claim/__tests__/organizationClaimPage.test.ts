import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import OrganizationClaimPage from "../OrganizationClaimPage.vue";
import type { OrganizationClaimBootstrap } from "../types";

const readyBootstrap: OrganizationClaimBootstrap = {
  state: "ready",
  membershipCommitteeEmail: "committee@example.com",
  organizationName: "Claimable Org",
  organizationId: 12,
  organizationWebsite: "https://example.com",
  organizationContactEmail: "contact@example.com",
  apiUrl: "/api/v1/organizations/claim/token",
};

function stubClaim(status: number, payload: object) {
  const fetchMock = vi.fn(async () => new Response(JSON.stringify(payload), { status }));
  vi.stubGlobal("fetch", fetchMock);
  const assign = vi.fn();
  vi.stubGlobal("location", { ...window.location, assign });
  return { fetchMock, assign };
}

describe("OrganizationClaimPage", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("renders the ready claim state", () => {
    const wrapper = mount(OrganizationClaimPage, { props: { bootstrap: readyBootstrap } });

    expect(wrapper.text()).toContain("Claimable Org");
    expect(wrapper.text()).toContain("contact@example.com");
    expect(wrapper.find("form").exists()).toBe(false);
    expect(wrapper.get('[data-claim-action="claim"]').text()).toBe("Claim organization");
  });

  it("says when the organization gave no website or contact email", () => {
    const wrapper = mount(OrganizationClaimPage, {
      props: { bootstrap: { ...readyBootstrap, organizationWebsite: "", organizationContactEmail: "" } },
    });

    expect(wrapper.findAll("dd").map((dd) => dd.text())).toEqual(["Claimable Org", "Not provided.", "Not provided."]);
  });

  it("claims through the API and opens the organization", async () => {
    const { fetchMock, assign } = stubClaim(200, { ok: true, organization_id: 12 });
    const wrapper = mount(OrganizationClaimPage, { props: { bootstrap: readyBootstrap } });

    await wrapper.get('[data-claim-action="claim"]').trigger("click");
    await flushPromises();

    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/organizations/claim/token");
    expect(init.method).toBe("POST");
    expect((init.headers as Record<string, string>)["X-CSRFToken"]).toBe("csrf-token");
    expect(assign).toHaveBeenCalledWith("/organization/12/");
  });

  it("shows why a claim failed", async () => {
    const { assign } = stubClaim(409, {
      ok: false,
      error: "You already represent an organization and cannot claim another.",
    });
    const wrapper = mount(OrganizationClaimPage, { props: { bootstrap: readyBootstrap } });

    await wrapper.get('[data-claim-action="claim"]').trigger("click");
    await flushPromises();

    expect(assign).not.toHaveBeenCalled();
    expect(wrapper.get('[role="alert"]').text()).toBe("You already represent an organization and cannot claim another.");
    expect(wrapper.find('[data-claim-action="claim"]').exists()).toBe(true);
  });

  it("switches to the state the API reports when the claim link stopped working", async () => {
    stubClaim(400, { ok: false, state: "invalid" });
    const wrapper = mount(OrganizationClaimPage, { props: { bootstrap: readyBootstrap } });

    await wrapper.get('[data-claim-action="claim"]').trigger("click");
    await flushPromises();

    expect(wrapper.text()).toContain("This claim link no longer works.");
    expect(wrapper.text()).not.toContain("Claimable Org");
    expect(wrapper.find('[data-claim-action="claim"]').exists()).toBe(false);
  });

  it("offers the committee for a link that no longer works", () => {
    const wrapper = mount(OrganizationClaimPage, {
      props: {
        bootstrap: {
          ...readyBootstrap,
          state: "invalid",
          organizationId: 0,
          organizationName: "",
          organizationWebsite: "",
          organizationContactEmail: "",
        },
      },
    });

    expect(wrapper.text()).toContain("It may be old or incomplete. Try the newest email");
    expect(wrapper.get("a.btn").attributes("href")).toBe("mailto:committee@example.com");
  });

  it("takes the representative to their organization", () => {
    const wrapper = mount(OrganizationClaimPage, { props: { bootstrap: { ...readyBootstrap, state: "own" } } });

    expect(wrapper.text()).toContain("You already represent Claimable Org.");
    expect(wrapper.get("a.btn").attributes("href")).toBe("/organization/12/");
    expect(wrapper.find('[data-claim-action="claim"]').exists()).toBe(false);
  });
});
