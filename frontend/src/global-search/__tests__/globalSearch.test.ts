import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { mountGlobalSearch } from "../../entrypoints/globalSearch";
import { buildRoot } from "../../__tests__/helpers";
import GlobalSearch from "../GlobalSearch.vue";
import type { GlobalSearchBootstrap } from "../types";

const bootstrap: GlobalSearchBootstrap = {
  apiUrl: "/api/v1/search",
  usersUrl: "/users/",
  hasDirectoryAccess: true,
};

const results = {
  users: [{ username: "alice", full_name: "Alice <b>Example</b>" }],
  groups: [{ cn: "dev group", description: "" }],
  orgs: [{ id: 7, name: "Acme & Sons" }],
};

function stubSearchApi(payload: object = results) {
  const fetchMock = vi.fn(async (_input: RequestInfo | URL) => new Response(JSON.stringify(payload)));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

async function type(wrapper: ReturnType<typeof mount>, text: string): Promise<void> {
  await wrapper.get("#global-search-input").setValue(text);
  await vi.advanceTimersByTimeAsync(200);
  await flushPromises();
}

describe("GlobalSearch", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    document.body.innerHTML = "";
  });

  it("searches after a pause in typing and lists users, groups and organizations as links", async () => {
    const fetchMock = stubSearchApi();
    const wrapper = mount(GlobalSearch, { props: { bootstrap } });

    await wrapper.get("#global-search-input").setValue("a");
    await wrapper.get("#global-search-input").setValue("al");
    await vi.advanceTimersByTimeAsync(200);
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(String(fetchMock.mock.calls[0][0])).toBe("/api/v1/search?q=al");
    const menu = wrapper.get("#global-search-menu");
    expect(menu.classes()).toContain("show");
    expect(menu.get('a[href="/user/alice/"]').text()).toContain("alice");
    expect(menu.findAll("a").map((link) => link.attributes("href"))).toEqual([
      "/user/alice/",
      "/group/dev%20group/",
      "/organization/7/",
    ]);
    expect(menu.text()).toContain("Acme & Sons");
    // Names are text, never markup.
    expect(menu.find("b").exists()).toBe(false);
    expect(menu.text()).toContain("Alice <b>Example</b>");
  });

  it("searches only groups without directory access", async () => {
    const fetchMock = stubSearchApi({ groups: [{ cn: "dev", description: "Developers" }] });
    const wrapper = mount(GlobalSearch, { props: { bootstrap: { ...bootstrap, hasDirectoryAccess: false } } });

    await type(wrapper, "dev");

    const menu = wrapper.get("#global-search-menu");
    expect(menu.text()).toContain("Developers");
    expect(menu.text()).not.toContain("Users");
    expect(menu.text()).not.toContain("Organizations");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("words the box for what the viewer may search", () => {
    const full = mount(GlobalSearch, { props: { bootstrap } }).get("#global-search-input");
    const groupsOnly = mount(GlobalSearch, { props: { bootstrap: { ...bootstrap, hasDirectoryAccess: false } } }).get("#global-search-input");

    expect(full.attributes("placeholder")).toBe("Search users, groups and organizations...");
    expect(full.attributes("aria-label")).toBe("Search users, groups and organizations");
    expect(groupsOnly.attributes("placeholder")).toBe("Search groups...");
    expect(groupsOnly.attributes("aria-label")).toBe("Search groups");
  });

  it("shortens the hint on a narrow screen, and follows the screen's width", async () => {
    const listeners: Array<(event: { matches: boolean }) => void> = [];
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query === "(max-width: 767.98px)",
      addEventListener: (_type: string, listener: (event: { matches: boolean }) => void) => listeners.push(listener),
      removeEventListener: () => {},
    }));
    const input = mount(GlobalSearch, { props: { bootstrap } }).get("#global-search-input");

    expect(input.attributes("placeholder")).toBe("Search");
    expect(input.attributes("aria-label")).toBe("Search users, groups and organizations");

    listeners.forEach((listener) => listener({ matches: false }));
    await flushPromises();

    expect(input.attributes("placeholder")).toBe("Search users, groups and organizations...");
  });

  it("says what it did not find", async () => {
    stubSearchApi({ users: [], groups: [], orgs: [] });
    const wrapper = mount(GlobalSearch, { props: { bootstrap } });

    await type(wrapper, "zzz");

    const text = wrapper.get("#global-search-menu").text();
    expect(text).toContain("No users found");
    expect(text).toContain("No groups found");
    expect(text).toContain("No organizations found");
  });

  it("applies only the newest search when answers arrive out of order", async () => {
    const answers: Array<(response: Response) => void> = [];
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>((resolve) => answers.push(resolve))));
    const wrapper = mount(GlobalSearch, { props: { bootstrap } });

    await type(wrapper, "first");
    await type(wrapper, "second");
    answers[1](new Response(JSON.stringify({ users: [{ username: "second", full_name: "" }], groups: [], orgs: [] })));
    await flushPromises();
    answers[0](new Response(JSON.stringify({ users: [{ username: "first", full_name: "" }], groups: [], orgs: [] })));
    await flushPromises();

    const menu = wrapper.get("#global-search-menu");
    expect(menu.text()).toContain("second");
    expect(menu.text()).not.toContain("first");
  });

  it("closes on a failed search, an emptied box, Escape and a click elsewhere", async () => {
    stubSearchApi();
    const wrapper = mount(GlobalSearch, { props: { bootstrap }, attachTo: document.body });
    const menu = () => wrapper.get("#global-search-menu");

    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 500 })));
    await type(wrapper, "boom");
    expect(menu().classes()).not.toContain("show");

    stubSearchApi();
    await type(wrapper, "alice");
    expect(menu().classes()).toContain("show");
    await type(wrapper, "");
    expect(menu().classes()).not.toContain("show");

    await type(wrapper, "alice");
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    await flushPromises();
    expect(menu().classes()).not.toContain("show");

    await wrapper.get("#global-search-input").trigger("focus");
    await vi.advanceTimersByTimeAsync(200);
    await flushPromises();
    expect(menu().classes()).toContain("show");
    document.body.click();
    await flushPromises();
    expect(menu().classes()).not.toContain("show");
    wrapper.unmount();
  });

  it("submits the box to the users page for a full search", () => {
    const wrapper = mount(GlobalSearch, { props: { bootstrap } });

    const form = wrapper.get("form");
    expect(form.attributes("action")).toBe("/users/");
    expect(form.attributes("method")).toBe("get");
    expect(wrapper.get("#global-search-input").attributes("name")).toBe("q");
  });
});

describe("mountGlobalSearch", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("mounts from the navbar root's data attributes", () => {
    const root = buildRoot("data-global-search-root", {
      "data-global-search-api-url": "/api/v1/search",
      "data-global-search-users-url": "/users/",
      "data-global-search-directory-access": "true",
    });

    expect(mountGlobalSearch(root)).not.toBeNull();
    expect(root.querySelector("#global-search-input")).not.toBeNull();
  });

  it("does not mount without its API URL", () => {
    const root = buildRoot("data-global-search-root", { "data-global-search-users-url": "/users/" });

    expect(mountGlobalSearch(root)).toBeNull();
  });
});
