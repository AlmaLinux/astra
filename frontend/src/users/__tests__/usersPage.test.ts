import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import UsersPage from "../UsersPage.vue";

function usersResponse(): Response {
  return new Response(JSON.stringify({
    users: [{ username: "alice", full_name: "Alice User", avatar_url: "" }],
    pagination: {
      count: 1, page: 1, num_pages: 1, page_size: 28,
    },
  }));
}

describe("UsersPage", () => {
  beforeEach(() => {
    window.history.replaceState(null, "", "/users/?q=ali&page=2");
  });

  afterEach(() => {
    window.history.replaceState(null, "", "/");
    vi.restoreAllMocks();
  });

  it("turns the page in place, keeping the search", async () => {
    window.history.replaceState(null, "", "/users/?q=ali");
    const fetchMock = vi.fn(async (input: string) => {
      const page = Number(new URL(input, "http://localhost").searchParams.get("page") || 1);
      return new Response(JSON.stringify({
        users: [{ username: `ali${page}`, full_name: "", avatar_url: "" }],
        pagination: { count: 56, page, num_pages: 2, page_size: 28 },
      }));
    });
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(UsersPage, { props: { bootstrap: { usersApiUrl: "/api/v1/users" } } });
    await flushPromises();

    const next = wrapper.get('a.page-link[aria-label="Next"]');
    expect(next.attributes("href")).toBe("/users/?q=ali&page=2");
    await next.trigger("click");
    await flushPromises();

    expect(fetchMock.mock.calls.at(-1)?.[0]).toBe("/api/v1/users?q=ali&page=2");
    expect(wrapper.text()).toContain("ali2");
    expect(`${window.location.pathname}${window.location.search}`).toBe("/users/?q=ali&page=2");
  });

  it("searches in place from the search box, starting from the query in the URL", async () => {
    const fetchMock = vi.fn(async (_input: RequestInfo | URL) => usersResponse());
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(UsersPage, { props: { bootstrap: { usersApiUrl: "/api/v1/users" } } });
    await flushPromises();

    expect(String(fetchMock.mock.calls[0][0])).toBe("/api/v1/users?q=ali&page=2");
    const input = wrapper.get<HTMLInputElement>('input[name="q"]');
    expect(input.element.value).toBe("ali");

    await input.setValue("alice");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(String(fetchMock.mock.calls.at(-1)?.[0])).toBe("/api/v1/users?q=alice");
    expect(`${window.location.pathname}${window.location.search}`).toBe("/users/?q=alice");
    expect(wrapper.text()).toContain("Alice User");
  });
});
