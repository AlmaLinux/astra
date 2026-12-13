import { mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import UsersPage from "../UsersPage.vue";

function flushPromises(): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, 0);
  });
}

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
