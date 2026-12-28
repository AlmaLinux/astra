import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import GroupsPage from "../GroupsPage.vue";
import type { GroupsBootstrap } from "../types";

const bootstrap: GroupsBootstrap = {
  apiUrl: "/api/v1/groups",
};

describe("GroupsPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("loads and renders groups table rows", async () => {
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          q: "",
          items: [
            {
              cn: "infra",
              description: "Infrastructure",
              member_count: 12,
            },
          ],
          pagination: {
            count: 1,
            page: 1,
            num_pages: 1,
            page_size: 30,
          },
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(GroupsPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalled();
    expect(wrapper.text()).toContain("infra");
    expect(wrapper.text()).toContain("Infrastructure");
    expect(wrapper.text()).toContain("12");
    expect(wrapper.find('a[href="/group/infra/"]').exists()).toBe(true);
  });

  it("pages and searches through the URL, which back and forward then restore", async () => {
    // A hand-edited page number that is none is the first page.
    window.history.replaceState({}, "", "/groups/?page=abc");
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const params = new URL(String(input), "https://example.test").searchParams;
      const page = Number(params.get("page") ?? 1);
      return new Response(JSON.stringify({
        q: params.get("q") ?? "",
        items: [{ cn: `group-on-page-${page}`, description: "", member_count: 1 }],
        pagination: { count: 90, page, num_pages: 3, page_size: 30 },
      }));
    });
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(GroupsPage, { props: { bootstrap } });
    await flushPromises();
    expect(fetchMock).toHaveBeenLastCalledWith("/api/v1/groups", expect.anything());

    await wrapper.get('a[aria-label="Next"]').trigger("click");
    await flushPromises();
    expect(window.location.search).toBe("?page=2");

    await wrapper.get('input[name="q"]').setValue("infra");
    await wrapper.get("form").trigger("submit");
    await flushPromises();
    expect(window.location.search).toBe("?q=infra");

    window.history.replaceState({}, "", "/groups/?page=2");
    window.dispatchEvent(new PopStateEvent("popstate"));
    await flushPromises();

    expect(wrapper.text()).toContain("group-on-page-2");
    expect(wrapper.get<HTMLInputElement>('input[name="q"]').element.value).toBe("");
    wrapper.unmount();
    window.history.replaceState({}, "", "/");
  });

  it("ignores a slow response to a search the user has already replaced", async () => {
    const groupsResponse = (q: string) => new Response(JSON.stringify({
      q,
      items: q ? [{ cn: `${q}-group`, description: "", member_count: 1 }] : [],
      pagination: {
        count: 1, page: 1, num_pages: 1, page_size: 30,
      },
    }));
    const pending = new Map<string, (response: Response) => void>();
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
      const q = new URL(String(input), "https://example.test").searchParams.get("q") || "";
      if (!q) {
        return Promise.resolve(groupsResponse(""));
      }
      return new Promise<Response>((resolve) => pending.set(q, resolve));
    }));

    const wrapper = mount(GroupsPage, { props: { bootstrap } });
    await flushPromises();

    await wrapper.get('input[name="q"]').setValue("old");
    await wrapper.get("form").trigger("submit");
    await wrapper.get('input[name="q"]').setValue("new");
    await wrapper.get("form").trigger("submit");

    pending.get("new")?.(groupsResponse("new"));
    await flushPromises();
    pending.get("old")?.(groupsResponse("old"));
    await flushPromises();

    expect(wrapper.text()).toContain("new-group");
    expect(wrapper.text()).not.toContain("old-group");
    expect((wrapper.get('input[name="q"]').element as HTMLInputElement).value).toBe("new");
  });
});
