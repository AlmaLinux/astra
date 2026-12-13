import { mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import GroupsPage from "../GroupsPage.vue";
import type { GroupsBootstrap } from "../types";

function flushPromises(): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, 0);
  });
}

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

  it("sends q query when searching", async () => {
    const fetchMock = vi.fn(async (_input: RequestInfo | URL) => {
      return new Response(
        JSON.stringify({
          q: "infra",
          items: [],
          pagination: {
            count: 0,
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

    await wrapper.get('input[name="q"]').setValue("infra");
    await wrapper.get('form').trigger("submit");
    await flushPromises();
    await flushPromises();

    const fetchCalls = fetchMock.mock.calls.map(([url]) => String(url));
    expect(fetchCalls.some((url) => url.includes("q=infra"))).toBe(true);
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
