import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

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
      "/users/?q=al",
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

  it("closes the list when the focus leaves the search, and not when it moves to a result", async () => {
    stubSearchApi();
    const outside = document.body.appendChild(document.createElement("button"));
    const wrapper = mount(GlobalSearch, { props: { bootstrap }, attachTo: document.body });
    const input = wrapper.get<HTMLInputElement>("#global-search-input");
    input.element.focus();
    await type(wrapper, "al");
    const menu = wrapper.get("#global-search-menu");

    wrapper.get<HTMLAnchorElement>('a[href="/user/alice/"]').element.focus();
    await flushPromises();
    expect(menu.classes()).toContain("show");

    outside.focus();
    await flushPromises();
    expect(menu.classes()).not.toContain("show");
    expect(input.attributes("aria-expanded")).toBe("false");

    // Leaving before the pause in typing is over opens nothing later.
    input.element.focus();
    await input.setValue("ali");
    outside.focus();
    await vi.advanceTimersByTimeAsync(200);
    await flushPromises();
    expect(menu.classes()).not.toContain("show");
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
    const full = mount(GlobalSearch, { props: { bootstrap } });
    await type(full, "zzz");
    expect(full.get("#global-search-menu [role=status]").text()).toBe("No users, groups or organizations match 'zzz'.");

    stubSearchApi({ groups: [] });
    const groupsOnly = mount(GlobalSearch, { props: { bootstrap: { ...bootstrap, hasDirectoryAccess: false } } });
    await type(groupsOnly, "comittee");
    expect(groupsOnly.get("#global-search-menu [role=status]").text()).toBe("No groups match 'comittee'.");

    stubSearchApi({ users: [], groups: [{ cn: "dev", description: "" }], orgs: [] });
    await type(full, "dev");
    expect(full.get("#global-search-menu").text()).toContain("No users match 'dev'.");
  });

  function stubLocation() {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    return assign;
  }

  /** The option a screen reader hears as marked. */
  function marked(wrapper: ReturnType<typeof mount>): string | undefined {
    const id = wrapper.get("#global-search-input").attributes("aria-activedescendant");
    if (!id) {
      return undefined;
    }
    const option = wrapper.get(`#${id}`);
    expect(option.attributes("aria-selected")).toBe("true");
    expect(wrapper.findAll('[role="option"][aria-selected="true"]')).toHaveLength(1);
    return option.attributes("href");
  }

  // The form's submit is what both Enter in the box and the search button do.
  async function submit(wrapper: ReturnType<typeof mount>): Promise<void> {
    await wrapper.get("form").trigger("submit");
    await flushPromises();
  }

  async function press(wrapper: ReturnType<typeof mount>, key: string): Promise<void> {
    await wrapper.get("#global-search-input").trigger("keydown", { key });
    await flushPromises();
  }

  function deferredFetch() {
    const answers: Array<(response: Response) => void> = [];
    const fetchMock = vi.fn(() => new Promise<Response>((resolve) => answers.push(resolve)));
    vi.stubGlobal("fetch", fetchMock);
    const answer = async (index: number, payload: object, status = 200): Promise<void> => {
      answers[index](new Response(JSON.stringify(payload), { status }));
      await flushPromises();
    };
    return { fetchMock, answer };
  }

  it("marks the first result and opens it on Enter", async () => {
    stubSearchApi();
    const assign = stubLocation();
    const wrapper = mount(GlobalSearch, { props: { bootstrap } });

    await type(wrapper, "al");
    expect(wrapper.get("#global-search-input").attributes("role")).toBe("combobox");
    expect(wrapper.get("#global-search-input").attributes("aria-expanded")).toBe("true");
    expect(marked(wrapper)).toBe("/user/alice/");
    await submit(wrapper);

    expect(assign).toHaveBeenCalledExactlyOnceWith("/user/alice/");
  });

  it("moves the mark with the arrow keys, round to the full users list", async () => {
    stubSearchApi();
    const assign = stubLocation();
    const wrapper = mount(GlobalSearch, { props: { bootstrap } });
    await type(wrapper, "a&b");

    await press(wrapper, "ArrowDown");
    expect(marked(wrapper)).toBe("/group/dev%20group/");
    await press(wrapper, "ArrowUp");
    await press(wrapper, "ArrowUp");
    expect(marked(wrapper)).toBe("/users/?q=a%26b");
    await press(wrapper, "ArrowDown");
    expect(marked(wrapper)).toBe("/user/alice/");
    await press(wrapper, "ArrowUp");
    await submit(wrapper);

    expect(assign).toHaveBeenCalledExactlyOnceWith("/users/?q=a%26b");
  });

  it("marks the result that has the focus or is under the moving mouse", async () => {
    stubSearchApi();
    const wrapper = mount(GlobalSearch, { props: { bootstrap } });
    await type(wrapper, "al");

    await wrapper.get('a[href="/organization/7/"]').trigger("focus");
    expect(marked(wrapper)).toBe("/organization/7/");
    await wrapper.get('a[href="/group/dev%20group/"]').trigger("mousemove");
    expect(marked(wrapper)).toBe("/group/dev%20group/");
  });

  it("waits for the results when Enter comes first", async () => {
    const { fetchMock, answer } = deferredFetch();
    const assign = stubLocation();
    const wrapper = mount(GlobalSearch, { props: { bootstrap } });

    await wrapper.get("#global-search-input").setValue("al");
    await submit(wrapper);
    // Sent at once, not after the pause, and only once.
    await vi.advanceTimersByTimeAsync(200);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(assign).not.toHaveBeenCalled();
    await submit(wrapper);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await answer(0, results);

    expect(assign).toHaveBeenCalledExactlyOnceWith("/user/alice/");
  });

  it("never opens a result of text the box no longer holds", async () => {
    const { answer } = deferredFetch();
    const assign = stubLocation();
    const wrapper = mount(GlobalSearch, { props: { bootstrap } });

    await type(wrapper, "al");
    await answer(0, results);
    await wrapper.get("#global-search-input").setValue("zz");
    await submit(wrapper);
    // Typed on while Enter was waiting: neither the old nor the new text's answer is opened.
    await type(wrapper, "zzz");
    await answer(1, results);
    await answer(2, results);

    expect(assign).not.toHaveBeenCalled();
    expect(marked(wrapper)).toBe("/user/alice/");
  });

  it.each([
    ["fails", {}, 500],
    ["finds nothing", { users: [], groups: [], orgs: [] }, 200],
  ])("stays on the page when the search Enter is waiting for %s", async (_case, payload, status) => {
    const { answer } = deferredFetch();
    const assign = stubLocation();
    const wrapper = mount(GlobalSearch, { props: { bootstrap } });

    await wrapper.get("#global-search-input").setValue("zzz");
    await submit(wrapper);
    await answer(0, payload, status);
    if (status === 200) {
      expect(marked(wrapper)).toBeUndefined();
      await submit(wrapper);
    }

    expect(assign).not.toHaveBeenCalled();
  });

  it("never sends someone without directory access to the users page", async () => {
    stubSearchApi({ groups: [] });
    const assign = stubLocation();
    const wrapper = mount(GlobalSearch, { props: { bootstrap: { ...bootstrap, hasDirectoryAccess: false } } });

    await submit(wrapper);
    await type(wrapper, "comittee");
    await press(wrapper, "ArrowDown");
    await submit(wrapper);

    expect(assign).not.toHaveBeenCalled();
    expect(wrapper.html()).not.toContain("/users/");
    // Nor by the browser's own submit.
    expect(wrapper.get("form").attributes("action")).toBeUndefined();
  });

  it("closes the list on Escape, keeping the text, and Enter only reopens it", async () => {
    stubSearchApi();
    const assign = stubLocation();
    const wrapper = mount(GlobalSearch, { props: { bootstrap }, attachTo: document.body });
    await type(wrapper, "al");
    const option = wrapper.get<HTMLAnchorElement>('a[href="/user/alice/"]');
    option.element.focus();

    const escape = new KeyboardEvent("keydown", { key: "Escape", cancelable: true, bubbles: true });
    option.element.dispatchEvent(escape);
    await flushPromises();

    const input = wrapper.get<HTMLInputElement>("#global-search-input");
    // The browser would otherwise empty a search box.
    expect(escape.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(input.element);
    expect(input.attributes("aria-expanded")).toBe("false");
    expect(marked(wrapper)).toBeUndefined();

    await submit(wrapper);
    expect(assign).not.toHaveBeenCalled();
    expect(input.attributes("aria-expanded")).toBe("true");
    wrapper.unmount();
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
    // Neither a click in the box itself nor any other key closes it.
    await wrapper.get("#global-search-menu .dropdown-header").trigger("click");
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Tab" }));
    await flushPromises();
    expect(menu().classes()).toContain("show");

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

  it("drops an answer for a term the box no longer holds, and does not search an empty box on focus", async () => {
    const answers: Array<(response: Response) => void> = [];
    const fetchMock = vi.fn(() => new Promise<Response>((resolve) => answers.push(resolve)));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(GlobalSearch, { props: { bootstrap } });

    await type(wrapper, "first");
    // Typed on, but not yet paused long enough for the next search.
    await wrapper.get("#global-search-input").setValue("firstly");
    answers[0](new Response(JSON.stringify(results)));
    await flushPromises();

    expect(wrapper.get("#global-search-menu").text()).not.toContain("alice");

    await wrapper.get("#global-search-input").setValue("  ");
    await wrapper.get("#global-search-input").trigger("focus");
    await vi.advanceTimersByTimeAsync(200);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(wrapper.get("#global-search-menu").classes()).not.toContain("show");
  });

});
