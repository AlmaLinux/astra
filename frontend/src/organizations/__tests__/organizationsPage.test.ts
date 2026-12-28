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

  it("links the organizations whose details the viewer may open", async () => {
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

  // Both cards hold two pages, served the way the API echoes the requested state.
  function stubTwoPagedCards() {
    const fetchMock = vi.fn(async (input: string) => {
      const params = new URL(input, "http://localhost").searchParams;
      const paged = (kind: "sponsor" | "mirror") => {
        const page = Number(params.get(`page_${kind}`) || 1);
        return {
          q: params.get(`q_${kind}`) || "",
          items: [org(page, `${kind} on page ${page}`, [kind])],
          pagination: { count: 48, page, num_pages: 2, page_size: 24 },
        };
      };
      return new Response(
        JSON.stringify({
          can_manage_memberships: false,
          my_organization: null,
          sponsor_card: paged("sponsor"),
          mirror_card: paged("mirror"),
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);
    return fetchMock;
  }

  it("turns each card's page on its own and keeps both in the address", async () => {
    window.history.replaceState(null, "", "/organizations/");
    stubTwoPagedCards();
    const wrapper = mount(OrganizationsPage, { props: { bootstrap } });
    await flushPromises();
    const next = () => wrapper.findAll('a.page-link[aria-label="Next"]');

    await next()[1]!.trigger("click");
    await flushPromises();
    expect(wrapper.text()).toContain("mirror on page 2");
    expect(wrapper.text()).toContain("sponsor on page 1");
    expect(window.location.search).toBe("?page_mirror=2");

    await next()[0]!.trigger("click");
    await flushPromises();
    expect(wrapper.text()).toContain("sponsor on page 2");
    expect(window.location.search).toBe("?page_sponsor=2&page_mirror=2");
  });

  it("returns the mirror card to its first page when searching it", async () => {
    window.history.replaceState(null, "", "/organizations/?page_mirror=2");
    stubTwoPagedCards();
    const wrapper = mount(OrganizationsPage, { props: { bootstrap } });
    await flushPromises();
    expect(wrapper.text()).toContain("mirror on page 2");

    const input = wrapper.get('input[name="q_mirror"]');
    await input.setValue("acme");
    input.element.closest("form")!.dispatchEvent(new Event("submit", { cancelable: true }));
    await flushPromises();

    expect(wrapper.text()).toContain("mirror on page 1");
    expect(window.location.search).toBe("?q_mirror=acme");
  });

  it("reads a bookmark made before the page had two cards as the sponsor card's", async () => {
    window.history.replaceState(null, "", "/organizations/?q=acme&page=2");
    const fetchMock = stubTwoPagedCards();

    const wrapper = mount(OrganizationsPage, { props: { bootstrap } });
    await flushPromises();

    expect(fetchMock.mock.calls[0]?.[0]).toBe(`${bootstrap.apiUrl}?q_sponsor=acme&page_sponsor=2`);
    expect(wrapper.get<HTMLInputElement>('input[name="q_sponsor"]').element.value).toBe("acme");
  });

  it("says that organizations cannot be loaded", async () => {
    window.history.replaceState(null, "", "/organizations/");
    vi.stubGlobal("fetch", vi.fn(async () => new Response("<html>Server Error</html>", { status: 500 })));

    const wrapper = mount(OrganizationsPage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.text()).toContain("Unable to load organizations right now.");
    expect(wrapper.text()).not.toContain("My organization");
    // Nothing is known about the lists, so they must not claim to be empty.
    expect(wrapper.text()).not.toMatch(/No .* found/);
  });

  it("reports a failed page in its own card and loads that card again with the next request", async () => {
    window.history.replaceState(null, "", "/organizations/");
    const fetchMock = stubTwoPagedCards();
    const wrapper = mount(OrganizationsPage, { props: { bootstrap } });
    await flushPromises();
    const next = () => wrapper.findAll('a.page-link[aria-label="Next"]');

    fetchMock.mockResolvedValueOnce(new Response("<html>Server Error</html>", { status: 500 }));
    await next()[0]!.trigger("click");
    await flushPromises();
    expect(wrapper.text().match(/Unable to load organizations right now\./g)).toHaveLength(1);
    expect(wrapper.text()).not.toContain("sponsor on page");
    expect(wrapper.text()).toContain("mirror on page 1");

    await next()[1]!.trigger("click");
    await flushPromises();
    expect(wrapper.text()).not.toContain("Unable to load");
    expect(wrapper.text()).toContain("sponsor on page 2");
    expect(wrapper.text()).toContain("mirror on page 2");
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
