import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import OrganizationsPage from "../OrganizationsPage.vue";
import type { OrganizationCardItem, OrganizationsBootstrap } from "../types";

const bootstrap: OrganizationsBootstrap = {
  apiUrl: "/api/v1/organizations",
  createUrl: "/organizations/create/",
};

function pagination(count: number) {
  return {
    count,
    page: 1,
    num_pages: 1,
    page_size: 24,
  };
}

function card(items: OrganizationCardItem[], q = "") {
  return { q, items, pagination: pagination(items.length) };
}

function org(id: number, name: string, codes: string[], linkToDetail = false): OrganizationCardItem {
  return {
    id,
    name,
    status: "active",
    logo_url: "",
    link_to_detail: linkToDetail,
    memberships: codes.map((code) => ({ code, name: code.charAt(0).toUpperCase() + code.slice(1) })),
  };
}

describe("OrganizationsPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("loads and renders top card plus sponsor and mirror cards", async () => {
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          can_manage_memberships: false,
          my_organization: null,
          sponsor_card: card([org(10, "Sponsor Org", ["gold"])]),
          mirror_card: card([org(20, "Mirror Org", ["mirror"])]),
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(OrganizationsPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalled();
    expect(wrapper.text()).toContain("My organization");
    expect(wrapper.text()).toContain("Create an organization profile only if you are an employee");
    expect(wrapper.text()).toContain("Create organization");
    expect(wrapper.text()).not.toContain("You are its representative");
    expect(wrapper.text()).toContain("AlmaLinux Sponsor Members");
    expect(wrapper.text()).toContain("Mirror Sponsor Members");
    expect(wrapper.text()).toContain("Sponsor Org");
    expect(wrapper.text()).toContain("Mirror Org");
    expect(wrapper.find('a[href="/organization/10/"]').exists()).toBe(false);
    // Badge classes come from the membership type code.
    expect(wrapper.find(".membership-gold").text()).toBe("Gold");
    expect(wrapper.find(".membership-standard").text()).toBe("Mirror");
  });

  it("tells the committee that the mirror card also lists organizations without memberships", async () => {
    const response = (canManage: boolean) =>
      new Response(
        JSON.stringify({
          can_manage_memberships: canManage,
          my_organization: null,
          sponsor_card: card([]),
          mirror_card: card([]),
        }),
      );

    vi.stubGlobal("fetch", vi.fn(async () => response(true)));
    const committeeWrapper = mount(OrganizationsPage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();
    expect(committeeWrapper.text()).toContain("No AlmaLinux sponsor members found.");
    expect(committeeWrapper.text()).toContain("No mirror sponsor members or organizations without memberships found.");

    vi.stubGlobal("fetch", vi.fn(async () => response(false)));
    const memberWrapper = mount(OrganizationsPage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();
    expect(memberWrapper.text()).toContain("No mirror sponsor members found.");
  });

  it("renders representative detail links and keeps sponsor badges before mirror badges", async () => {
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          can_manage_memberships: true,
          my_organization: org(1, "Alice Org", ["sponsor", "mirror"], true),
          sponsor_card: card([org(10, "Sponsor Org", ["sponsor", "mirror"], true)]),
          mirror_card: card([]),
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(OrganizationsPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.find('a[href="/organization/1/"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/organization/10/"]').exists()).toBe(true);

    const renderedText = wrapper.text();
    expect(renderedText.indexOf("Sponsor")).toBeLessThan(renderedText.indexOf("Mirror"));
  });

  it("offers the representative their organization's details instead of the creation notice", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            can_manage_memberships: false,
            my_organization: org(1, "Alice Org", ["gold"], true),
            sponsor_card: card([]),
            mirror_card: card([]),
          }),
        ),
      ),
    );

    const wrapper = mount(OrganizationsPage, { props: { bootstrap } });
    // Nothing about creating one before the answer says whether there is one.
    expect(wrapper.text()).not.toContain("Create an organization");
    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).not.toContain("Create an organization");
    expect(wrapper.text()).not.toContain("Create organization");
    expect(wrapper.text()).toContain("You are its representative");
    expect(wrapper.get('a[href="/organization/1/edit/"]').text()).toBe("Edit details");
  });

  it("keeps mirror card visible while sponsor search is loading", async () => {
    let fetchCall = 0;
    const fetchMock = vi.fn(async (_url: string) => {
      fetchCall += 1;
      if (fetchCall === 1) {
        return new Response(
          JSON.stringify({
            can_manage_memberships: false,
            my_organization: null,
            sponsor_card: card([org(10, "Sponsor Org", ["sponsor"])]),
            mirror_card: card([org(20, "Mirror Org", ["mirror"])]),
          }),
        );
      }

      return new Promise<Response>((resolve) => {
        setTimeout(() => {
          resolve(
            new Response(
              JSON.stringify({
                can_manage_memberships: false,
                my_organization: null,
                sponsor_card: card([], "acme"),
                mirror_card: card([org(20, "Mirror Org", ["mirror"])]),
              }),
            ),
          );
        }, 50);
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(OrganizationsPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    const sponsorSearchInput = wrapper.find('input[name="q_sponsor"]');
    await sponsorSearchInput.setValue("acme");
    const sponsorForm = sponsorSearchInput.element.closest("form");
    sponsorForm?.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    await wrapper.vm.$nextTick();

    expect(wrapper.text()).toContain("Mirror Org");
  });
});
