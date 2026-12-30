import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { expectBroughtIntoView, watchScroll } from "../../shared/__tests__/confirmationSupport";
import RemoteSelect from "../../shared/components/RemoteSelect.vue";
import GroupDetailPage from "../GroupDetailPage.vue";
import type { GroupDetailBootstrap } from "../types";

function deferredResponse(): {
  promise: Promise<Response>;
  resolve: (response: Response) => void;
} {
  let resolve!: (response: Response) => void;
  const promise = new Promise<Response>((innerResolve) => {
    resolve = innerResolve;
  });
  return { promise, resolve };
}

const bootstrap = {
  infoApiUrl: "/api/v1/groups/infra/info",
  leadersApiUrl: "/api/v1/groups/infra/leaders",
  membersApiUrl: "/api/v1/groups/infra/members",
  actionUrl: "/api/v1/groups/infra/action",
  userSearchApiUrl: "/groups/member-users/search/",
  groupSearchApiUrl: "/groups/member-groups/search/",
  currentUsername: "admin",
  editUrlTemplate: "/group/__group_name__/edit/",
  agreementDetailUrlTemplate: "/settings/?tab=agreements&agreement=__agreement_cn__",
  agreementsListUrl: "/settings/?tab=agreements",
  chatConfig: {
    irc: { defaultServer: "irc.libera.chat" },
    matrix: { defaultServer: "matrix.org" },
    mattermost: { defaultServer: "chat.almalinux.org", defaultTeam: "almalinux" },
    matrixToArgs: "web-instance[element.io]=app.element.io",
  },
} as unknown as GroupDetailBootstrap;

function headerText(slot: string): string {
  return document.querySelector(`[${slot}]`)?.textContent?.trim() ?? "";
}

describe("GroupDetailPage", () => {
  // What group_detail.html renders around the app: the title, and slots for what needs the loaded group.
  beforeEach(() => {
    document.body.innerHTML =
      "<h1>infra</h1><span data-group-detail-member-count></span><div data-group-detail-header-actions></div>";
  });

  afterEach(() => {
    vi.restoreAllMocks();
    document.body.innerHTML = "";
  });

  it.each([
    ["loading", () => new Promise<Response>(() => {}), "Loading group details..."],
    ["load error", async () => new Response("{}", { status: 500 }), "Unable to load group details right now."],
    [
      "loaded",
      async (url: string) =>
        new Response(JSON.stringify(
          url.includes("/info")
            ? { group: { cn: "infra", description: "Infrastructure", fas_irc_channels: [], member_count: 1, is_member: true, is_sponsor: false, required_agreements: [], unsigned_usernames: [] } }
            : url.includes("/leaders")
              ? { leaders: { items: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 30 } } }
              : { members: { q: "", items: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 30 } }, member_groups: { items: [] } },
        )),
      "Infrastructure",
    ],
  ])("leaves the page's one heading to the shell: %s", async (state, respond, shown) => {
    vi.stubGlobal("fetch", vi.fn((input) => respond(String(input))));

    const wrapper = mount(GroupDetailPage, { props: { bootstrap }, attachTo: document.body });
    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain(shown);
    expect(document.querySelectorAll("h1")).toHaveLength(1);
    const loaded = state === "loaded";
    expect(headerText("data-group-detail-member-count")).toBe(loaded ? "1 member" : "");
    expect(headerText("data-group-detail-header-actions")).toBe(loaded ? "Leave group" : "");
  });

  it("loads and renders group details and members", async () => {
    const fetchMock = vi.fn(async (input) => {
      const url = String(input);
      if (url.includes("/info")) {
        return new Response(
          JSON.stringify({
            group: {
              cn: "infra",
              description: "Infrastructure",
              fas_url: "https://example.org/group/infra",
              fas_mailing_list: "infra@example.org",
              fas_discussion_url: "",
              fas_irc_channels: ["irc://#infra"],
              member_count: 2,
              is_member: true,
              is_sponsor: true,
              sponsor_groups: [{ cn: "ops" }],
              required_agreements: [],
              unsigned_usernames: [],
            },
          }),
        );
      }
      if (url.includes("/leaders")) {
        return new Response(
          JSON.stringify({
            leaders: {
              items: [
                { kind: "group", cn: "ops" },
                { kind: "user", username: "alice", full_name: "Alice Example", avatar_url: "/avatars/alice.png" },
              ],
              pagination: {
                count: 2,
                page: 1,
                num_pages: 1,
                page_size: 30,
              },
            },
          }),
        );
      }
      return new Response(
        JSON.stringify({
          members: {
            q: "",
            items: [
              { username: "alice", full_name: "Alice Example", avatar_url: "/avatars/alice.png", is_leader: true },
              { username: "bob", full_name: "Bob Example", avatar_url: "/avatars/bob.png", is_leader: false },
            ],
            pagination: {
              count: 2,
              page: 1,
              num_pages: 1,
              page_size: 30,
            },
          },
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(GroupDetailPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(wrapper.text()).toContain("infra");
    expect(wrapper.text()).toContain("Infrastructure");
    expect(wrapper.text()).toContain("Alice Example");
    expect(wrapper.text()).toContain("Bob Example");
    expect(wrapper.text()).toContain("alice");
    expect(wrapper.text()).toContain("bob");
    expect(wrapper.find('img[src="/avatars/alice.png"]').exists()).toBe(true);
    expect(wrapper.find('.card-tools a[href="/group/infra/edit/"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/group/infra/edit/"]').exists()).toBe(true);
    expect(wrapper.find('select[name="username"][data-ajax-url="/groups/member-users/search/"]').exists()).toBe(true);
    expect(wrapper.find('select[name="group_name"][data-ajax-url="/groups/member-groups/search/"]').exists()).toBe(true);
    expect(wrapper.find('form[data-member-user-form="true"] .d-flex.align-items-stretch').exists()).toBe(true);
    expect(wrapper.find('form[data-member-group-form="true"] .d-flex.align-items-stretch').exists()).toBe(true);
    expect(wrapper.find('form[data-member-user-form="true"] .flex-grow-1 select[name="username"]').exists()).toBe(true);
    expect(wrapper.find('form[data-member-user-form="true"] .flex-grow-1').attributes("style")).toContain("min-width: 0");
    const addMember = wrapper.get('form[data-member-user-form="true"] .d-flex.align-items-stretch > span.d-flex > button');
    expect(addMember.text()).toBe("Add");
    expect(addMember.attributes("disabled")).toBeDefined();
    expect(addMember.element.parentElement?.getAttribute("title")).toBe("Select a user first.");
    expect(wrapper.find('form[data-member-group-form="true"] .flex-grow-1 select[name="group_name"]').exists()).toBe(true);
    expect(wrapper.find('form[data-member-group-form="true"] .flex-grow-1').attributes("style")).toContain("min-width: 0");
    const addGroup = wrapper.get('form[data-member-group-form="true"] .d-flex.align-items-stretch > span.d-flex > button');
    expect(addGroup.text()).toBe("Add group");
    expect(addGroup.attributes("disabled")).toBeDefined();
    expect(addGroup.element.parentElement?.getAttribute("title")).toBe("Select a group first.");
  });

  it("renders linked chat channels when values are parseable and plain text otherwise", async () => {
    const fetchMock = vi.fn(async (input) => {
      const url = String(input);
      if (url.includes("/info")) {
        return new Response(
          JSON.stringify({
            group: {
              cn: "infra",
              description: "Infrastructure",
              fas_url: "",
              fas_mailing_list: "",
              fas_discussion_url: "",
              fas_irc_channels: ["irc://#infra", "mattermost://channels/atomicsig", "not a channel"],
              member_count: 2,
              is_member: true,
              is_sponsor: true,
              sponsor_groups: [],
              required_agreements: [],
              unsigned_usernames: [],
            },
          }),
        );
      }
      if (url.includes("/leaders")) {
        return new Response(JSON.stringify({ leaders: { items: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 30 } } }));
      }
      return new Response(JSON.stringify({ members: { q: "", items: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 30 } } }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(GroupDetailPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.find('a[href="ircs://irc.libera.chat/#infra"]').text()).toBe("#infra");
    expect(wrapper.find('a[href="https://chat.almalinux.org/almalinux/channels/atomicsig"]').text()).toBe("~atomicsig");
    expect(wrapper.findAll(".profile-chat-item").some((item) => item.text().includes("not a channel"))).toBe(true);
    expect(wrapper.find('a[href="not a channel"]').exists()).toBe(false);
  });

  it("shows non-http group URLs as text, never as links", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input) => {
      const url = String(input);
      if (url.includes("/info")) {
        return new Response(
          JSON.stringify({
            group: {
              cn: "infra",
              description: "Infrastructure",
              fas_url: "javascript:alert(1)",
              fas_mailing_list: "",
              fas_discussion_url: "data:text/html,hi",
              fas_irc_channels: [],
              member_count: 2,
              is_member: true,
              is_sponsor: true,
              sponsor_groups: [],
              required_agreements: [],
              unsigned_usernames: [],
            },
          }),
        );
      }
      if (url.includes("/leaders")) {
        return new Response(JSON.stringify({ leaders: { items: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 30 } } }));
      }
      return new Response(JSON.stringify({ members: { q: "", items: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 30 } } }));
    }));

    const wrapper = mount(GroupDetailPage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("javascript:alert(1)");
    expect(wrapper.text()).toContain("data:text/html,hi");
    expect(wrapper.findAll("a").filter((link) => /^(javascript|data):/.test(link.attributes("href") ?? ""))).toHaveLength(0);
  });

  it("renders the info card and loading states before leaders and members finish loading", async () => {
    const leadersDeferred = deferredResponse();
    const membersDeferred = deferredResponse();
    const fetchMock = vi.fn((input) => {
      const url = String(input);
      if (url.includes("/info")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              group: {
                cn: "infra",
                description: "Infrastructure",
                fas_url: "",
                fas_mailing_list: "",
                fas_discussion_url: "",
                fas_irc_channels: [],
                member_count: 0,
                is_member: true,
                is_sponsor: false,
                required_agreements: [],
                unsigned_usernames: [],
              },
            }),
          ),
        );
      }
      if (url.includes("/leaders")) {
        return leadersDeferred.promise;
      }
      return membersDeferred.promise;
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(GroupDetailPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(headerText("data-group-detail-member-count")).toBe("0 members");
    expect(wrapper.text()).toContain("Infrastructure");
    expect(wrapper.text()).toContain("Group info");
    expect(wrapper.findAll(".spinner-border").length).toBeGreaterThanOrEqual(2);
  });

  it("right-aligns member search and hides promote for existing team leads", async () => {
    const fetchMock = vi.fn(async (input) => {
      const url = String(input);
      if (url.includes("/info")) {
        return new Response(JSON.stringify({ group: { cn: "infra", description: "Infrastructure", fas_url: "", fas_mailing_list: "", fas_discussion_url: "", fas_irc_channels: [], member_count: 2, is_member: true, is_sponsor: true, sponsor_groups: [], required_agreements: [], unsigned_usernames: [] } }));
      }
      if (url.includes("/leaders")) {
        return new Response(JSON.stringify({ leaders: { items: [{ kind: "user", username: "alice", full_name: "Alice Example", avatar_url: "/avatars/alice.png" }], pagination: { count: 1, page: 1, num_pages: 1, page_size: 30 } } }));
      }
      return new Response(JSON.stringify({ members: { q: "", items: [{ username: "alice", full_name: "Alice Example", avatar_url: "/avatars/alice.png", is_leader: true }, { username: "bob", full_name: "Bob Example", avatar_url: "/avatars/bob.png", is_leader: false }], pagination: { count: 2, page: 1, num_pages: 1, page_size: 30 } } }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(GroupDetailPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.find(".card-tools .input-group").exists()).toBe(true);
    expect(wrapper.findAll('button[aria-label="Promote to Team Lead"]').length).toBe(1);
    expect(wrapper.findAll('button[aria-label="Remove member"]').length).toBe(2);
  });

  it("paginates members without refetching info or leaders", async () => {
    const fetchMock = vi.fn(async (input) => {
      const url = String(input);
      if (url.includes("/info")) {
        return new Response(JSON.stringify({ group: { cn: "infra", description: "Infrastructure", fas_url: "", fas_mailing_list: "", fas_discussion_url: "", fas_irc_channels: [], member_count: 4, is_member: true, is_sponsor: true, required_agreements: [], unsigned_usernames: [] } }));
      }
      if (url.includes("/leaders")) {
        return new Response(JSON.stringify({ leaders: { items: [{ kind: "user", username: "alice", full_name: "Alice Example", avatar_url: "/avatars/alice.png" }], pagination: { count: 1, page: 1, num_pages: 1, page_size: 30 } } }));
      }
      if (url.includes("page=2")) {
        return new Response(JSON.stringify({ members: { q: "", items: [{ username: "carol", full_name: "Carol Example", avatar_url: "/avatars/carol.png", is_leader: false }, { username: "dave", full_name: "Dave Example", avatar_url: "/avatars/dave.png", is_leader: false }], pagination: { count: 4, page: 2, num_pages: 2, page_size: 2 } } }));
      }
      return new Response(JSON.stringify({ members: { q: "", items: [{ username: "alice", full_name: "Alice Example", avatar_url: "/avatars/alice.png", is_leader: true }, { username: "bob", full_name: "Bob Example", avatar_url: "/avatars/bob.png", is_leader: false }], pagination: { count: 4, page: 1, num_pages: 2, page_size: 2 } } }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(GroupDetailPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(3);

    await wrapper.findAll('a[aria-label="Next"]')[0].trigger("click");
    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(4);
    expect(String(fetchMock.mock.calls[3]?.[0] || "")).toContain("/members?page=2");
    expect(wrapper.text()).toContain("Carol Example");
    expect(wrapper.text()).not.toContain("Bob Example");
  });

  it("paginates leaders without refetching info or members", async () => {
    const fetchMock = vi.fn(async (input) => {
      const url = String(input);
      if (url.includes("/info")) {
        return new Response(JSON.stringify({ group: { cn: "infra", description: "Infrastructure", fas_url: "", fas_mailing_list: "", fas_discussion_url: "", fas_irc_channels: [], member_count: 2, is_member: true, is_sponsor: true, required_agreements: [], unsigned_usernames: [] } }));
      }
      if (url.includes("leaders?page=2")) {
        return new Response(JSON.stringify({ leaders: { items: [{ kind: "user", username: "carol", full_name: "Carol Lead", avatar_url: "/avatars/carol.png" }], pagination: { count: 3, page: 2, num_pages: 2, page_size: 2 } } }));
      }
      if (url.includes("/leaders")) {
        return new Response(JSON.stringify({ leaders: { items: [{ kind: "group", cn: "ops" }, { kind: "user", username: "alice", full_name: "Alice Example", avatar_url: "/avatars/alice.png" }], pagination: { count: 3, page: 1, num_pages: 2, page_size: 2 } } }));
      }
      return new Response(JSON.stringify({ members: { q: "", items: [{ username: "alice", full_name: "Alice Example", avatar_url: "/avatars/alice.png", is_leader: true }, { username: "bob", full_name: "Bob Example", avatar_url: "/avatars/bob.png", is_leader: false }], pagination: { count: 2, page: 1, num_pages: 1, page_size: 30 } } }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(GroupDetailPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(3);

    await wrapper.findAll('a[aria-label="Next"]')[0].trigger("click");
    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(4);
    expect(String(fetchMock.mock.calls[3]?.[0] || "")).toContain("/leaders?page=2");
    expect(wrapper.text()).toContain("Carol Lead");
    expect(wrapper.text()).toContain("Alice Example");
    expect(wrapper.text()).not.toContain("ops");
  });

  it("keeps the newest team-leads page when an older reload answers last", async () => {
    window.history.replaceState({}, "", "/group/infra/?leaders_page=2");
    const pageOne = { leaders: { items: [{ kind: "user", username: "alice", full_name: "Alice Example", avatar_url: "" }], pagination: { count: 2, page: 1, num_pages: 2, page_size: 1 } } };
    const pageTwo = { leaders: { items: [{ kind: "user", username: "carol", full_name: "Carol Lead", avatar_url: "" }], pagination: { count: 2, page: 2, num_pages: 2, page_size: 1 } } };
    let releaseStalePageTwo: () => void = () => undefined;
    let pageTwoCalls = 0;
    vi.stubGlobal("fetch", vi.fn(async (input, init) => {
      const url = String(input);
      if (init?.method === "POST") {
        return new Response(JSON.stringify({ ok: true }));
      }
      if (url.includes("/info")) {
        return new Response(JSON.stringify({ group: { cn: "infra", description: "", fas_url: "", fas_mailing_list: "", fas_discussion_url: "", fas_irc_channels: [], member_count: 0, is_member: true, is_sponsor: true, required_agreements: [], unsigned_usernames: [] } }));
      }
      if (url.includes("leaders?page=2")) {
        pageTwoCalls += 1;
        if (pageTwoCalls === 2) {
          // The reload after the action answers only after the user moved to page 1.
          await new Promise<void>((resolve) => { releaseStalePageTwo = resolve; });
        }
        return new Response(JSON.stringify(pageTwo));
      }
      if (url.includes("/leaders")) {
        return new Response(JSON.stringify(pageOne));
      }
      return new Response(JSON.stringify({ members: { q: "", items: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 30 } }, member_groups: { items: [] } }));
    }));

    const wrapper = mount(GroupDetailPage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();
    expect(wrapper.text()).toContain("Carol Lead");

    const groupSelect = wrapper.get('select[name="group_name"]');
    (groupSelect.element as HTMLSelectElement).append(new Option("child-c", "child-c", true, true));
    await groupSelect.setValue("child-c");
    await wrapper.get('form[data-member-group-form="true"]').trigger("submit");
    await flushPromises();

    await wrapper.findAll('a[aria-label="Previous"]')[0].trigger("click");
    await flushPromises();
    releaseStalePageTwo();
    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("Alice Example");
    expect(wrapper.text()).not.toContain("Carol Lead");
    window.history.replaceState({}, "", "/");
  });

  it("renders member groups inline in the Members grid and posts add member group actions", async () => {
    const fetchMock = vi.fn(async (input, init) => {
      const url = String(input);
      if (init?.method === "POST") {
        return new Response(JSON.stringify({ ok: true }));
      }
      if (url.includes("/info")) {
        return new Response(JSON.stringify({ group: { cn: "infra", description: "Infrastructure", fas_url: "", fas_mailing_list: "", fas_discussion_url: "", fas_irc_channels: [], member_count: 2, is_member: true, is_sponsor: true, required_agreements: [], unsigned_usernames: [] } }));
      }
      if (url.includes("/leaders")) {
        return new Response(JSON.stringify({ leaders: { items: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 30 } } }));
      }
      return new Response(JSON.stringify({ members: { q: "", items: [{ username: "alice", full_name: "Alice Example", avatar_url: "/avatars/alice.png", is_leader: true }], pagination: { count: 1, page: 1, num_pages: 1, page_size: 30 } }, member_groups: { items: [{ cn: "child-a" }, { cn: "child-b" }] } }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(GroupDetailPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    const cardTitles = wrapper.findAll(".card-title").map((title) => title.text());
    const membersHeading = wrapper.findAll(".card-title").find((title) => /^Member(s)?$/.test(title.text()));
    const membersCard = membersHeading?.element.closest(".card");

    expect(cardTitles).not.toContain("Member groups");
    expect(membersCard).toBeTruthy();
    expect(membersCard?.querySelector('a[href="/group/child-a/"]')).not.toBeNull();
    expect(membersCard?.querySelector('a[href="/group/child-b/"]')).not.toBeNull();
    expect(membersCard?.textContent).toContain("Alice Example");
    expect(membersCard?.textContent).toContain("child-a");
    expect(membersCard?.textContent).toContain("child-b");

    const groupSelect = wrapper.get('select[name="group_name"]');
    const nativeGroupSelect = groupSelect.element as HTMLSelectElement;
    nativeGroupSelect.append(new Option("child-c", "child-c", true, true));
    await groupSelect.setValue("child-c");
    const addGroup = wrapper.get('form[data-member-group-form="true"] button[type="submit"]');
    expect(addGroup.attributes("disabled")).toBeUndefined();
    expect(addGroup.element.parentElement?.getAttribute("title")).toBe("Add group");
    await wrapper.get('form[data-member-group-form="true"]').trigger("submit");
    await flushPromises();
    await flushPromises();

    const postCall = fetchMock.mock.calls.find(([, init]) => init?.method === "POST");
    expect(postCall).toBeTruthy();
    expect(postCall?.[0]).toBe("/api/v1/groups/infra/action");
    expect(postCall?.[1]?.body).toBe(JSON.stringify({ action: "add_member_group", group_name: "child-c" }));
  });

  it("lets team leads add a user picked through select2", async () => {
    const vueErrors = vi.spyOn(console, "error");
    const fetchMock = vi.fn(async (input, init) => {
      const url = String(input);
      if (init?.method === "POST") {
        return new Response(JSON.stringify({ ok: true }));
      }
      if (url.includes("/info")) {
        return new Response(JSON.stringify({ group: { cn: "infra", description: "", fas_url: "", fas_mailing_list: "", fas_discussion_url: "", fas_irc_channels: [], member_count: 0, is_member: true, is_sponsor: true, required_agreements: [], unsigned_usernames: [] } }));
      }
      if (url.includes("/leaders")) {
        return new Response(JSON.stringify({ leaders: { items: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 30 } } }));
      }
      return new Response(JSON.stringify({ members: { q: "", items: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 30 } }, member_groups: { items: [] } }));
    });
    vi.stubGlobal("fetch", fetchMock);
    // select2 announces selections through jQuery only, never as native change events.
    type Select2Handler = (event: { params?: { data?: { id: string; text: string } } }) => void;
    const select2Handlers = new Map<string, Select2Handler>();
    const jquery = Object.assign(
      (element: Element) => ({
        select2: vi.fn(),
        on: (events: string, handler: Select2Handler) => select2Handlers.set(`${element.getAttribute("name")} ${events}`, handler),
        trigger: vi.fn(),
      }),
      { fn: { select2: vi.fn() } },
    );
    vi.stubGlobal("jQuery", jquery);

    const wrapper = mount(GroupDetailPage, { props: { bootstrap }, attachTo: document.body });
    await flushPromises();
    await flushPromises();

    const select = wrapper.get<HTMLSelectElement>('select[name="username"]').element;
    select.append(new Option("bob", "bob", true, true));
    select2Handlers.get("username select2:select")?.({ params: { data: { id: "bob", text: "bob" } } });
    await flushPromises();

    const addButton = () => wrapper.get('form[data-member-user-form="true"] button[type="submit"]');
    expect(addButton().attributes("disabled")).toBeUndefined();

    // select2 owns the picker's options, so resetting it after the add must not break rendering.
    await wrapper.get('form[data-member-user-form="true"]').trigger("submit");
    await flushPromises();
    await flushPromises();
    const post = fetchMock.mock.calls.find(([, init]) => init?.method === "POST");
    expect(post?.[1]?.body).toBe(JSON.stringify({ action: "add_member", username: "bob" }));
    expect(addButton().attributes("disabled")).toBeDefined();
    expect(addButton().element.parentElement?.getAttribute("title")).toBe("Select a user first.");
    expect(vueErrors).not.toHaveBeenCalled();
    wrapper.unmount();
    vi.unstubAllGlobals();
  });

  it("posts remove member group actions through the confirm flow", async () => {
    const fetchMock = vi.fn(async (input, init) => {
      const url = String(input);
      if (init?.method === "POST") {
        return new Response(JSON.stringify({ ok: true }));
      }
      if (url.includes("/info")) {
        return new Response(JSON.stringify({ group: { cn: "infra", description: "Infrastructure", fas_url: "", fas_mailing_list: "", fas_discussion_url: "", fas_irc_channels: [], member_count: 2, is_member: true, is_sponsor: true, required_agreements: [], unsigned_usernames: [] } }));
      }
      if (url.includes("/leaders")) {
        return new Response(JSON.stringify({ leaders: { items: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 30 } } }));
      }
      return new Response(JSON.stringify({ members: { q: "", items: [{ username: "alice", full_name: "Alice Example", avatar_url: "/avatars/alice.png", is_leader: true }], pagination: { count: 1, page: 1, num_pages: 1, page_size: 30 } }, member_groups: { items: [{ cn: "child-a" }] } }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(GroupDetailPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    await wrapper.get('button[aria-label="Remove member group"]').trigger("click");
    expect(wrapper.text()).toContain("Remove member group?");
    expect(wrapper.text()).toContain("Remove child-a from this group?");

    const postCallsBeforeConfirm = fetchMock.mock.calls.filter(([, init]) => init?.method === "POST");
    expect(postCallsBeforeConfirm).toHaveLength(0);

    const confirmButtons = wrapper.findAll("button").filter((button) => button.text() === "Confirm");
    expect(confirmButtons).toHaveLength(1);
    await confirmButtons[0].trigger("click");
    await flushPromises();
    await flushPromises();

    const postCalls = fetchMock.mock.calls.filter(([, init]) => init?.method === "POST");
    expect(postCalls).toHaveLength(1);
    expect(postCalls[0]?.[0]).toBe("/api/v1/groups/infra/action");
    expect(postCalls[0]?.[1]?.body).toBe(JSON.stringify({ action: "remove_member_group", group_name: "child-a" }));
  });

  it("renders parity actions for nested groups and posts Team Lead group mutations", async () => {
    const fetchMock = vi.fn(async (input, init) => {
      const url = String(input);
      if (init?.method === "POST") {
        return new Response(JSON.stringify({ ok: true }));
      }
      if (url.includes("/info")) {
        return new Response(JSON.stringify({ group: { cn: "infra", description: "Infrastructure", fas_url: "", fas_mailing_list: "", fas_discussion_url: "", fas_irc_channels: [], member_count: 2, is_member: true, is_sponsor: true, required_agreements: [], unsigned_usernames: [] } }));
      }
      if (url.includes("/leaders")) {
        return new Response(JSON.stringify({ leaders: { items: [{ kind: "group", cn: "child-leads" }], pagination: { count: 1, page: 1, num_pages: 1, page_size: 30 } } }));
      }
      return new Response(JSON.stringify({ members: { q: "", items: [], pagination: { count: 2, page: 1, num_pages: 1, page_size: 30 } }, member_groups: { items: [{ cn: "child-member" }, { cn: "child-leads" }] } }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(GroupDetailPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.findAll('button[aria-label="Promote group to Team Lead"]').length).toBe(1);
    expect(wrapper.findAll('button[aria-label="Remove Team Lead"]').length).toBe(1);
    expect(wrapper.findAll('button[aria-label="Remove member group"]').length).toBe(2);

    const promoteButton = wrapper.get('button[aria-label="Promote group to Team Lead"]');
    expect(promoteButton.find("i").classes()).toContain("fa-person-arrow-up-from-line");

    const removeMemberButtons = wrapper.findAll('button[aria-label="Remove member group"]');
    expect(removeMemberButtons[0]?.find("i").classes()).toContain("fa-user-minus");

    expect(wrapper.get('button[aria-label="Remove Team Lead"]').find("i").classes()).toContain("fa-person-arrow-down-to-line");

    await promoteButton.trigger("click");
    expect(wrapper.text()).toContain("Promote member group to Team Lead?");
    expect(wrapper.text()).toContain("Promote child-member to Team Lead for this group?");

    let confirmButtons = wrapper.findAll("button").filter((button) => button.text() === "Confirm");
    expect(confirmButtons).toHaveLength(1);
    await confirmButtons[0].trigger("click");
    await flushPromises();
    await flushPromises();

    await wrapper.get('button[aria-label="Remove Team Lead"]').trigger("click");
    expect(wrapper.text()).toContain("Demote Team Lead?");
    expect(wrapper.text()).toContain("Remove Team Lead access for child-leads?");

    confirmButtons = wrapper.findAll("button").filter((button) => button.text() === "Confirm");
    expect(confirmButtons).toHaveLength(1);
    await confirmButtons[0].trigger("click");
    await flushPromises();
    await flushPromises();

    const postCalls = fetchMock.mock.calls.filter(([, callInit]) => callInit?.method === "POST");
    expect(postCalls).toHaveLength(2);
    expect(postCalls[0]?.[1]?.body).toBe(JSON.stringify({ action: "promote_member_group", group_name: "child-member" }));
    expect(postCalls[1]?.[1]?.body).toBe(JSON.stringify({ action: "demote_sponsor_group", group_name: "child-leads" }));
  });

});

/**
 * A group with a leading group, the leads "admin" (the viewer) and "alice", the member group
 * "child" and the members "alice" and "bob".
 */
function stubGroupApi(
  group: Record<string, unknown> = {},
  answer: { body: object; status: number } = { body: { ok: true }, status: 200 },
): ReturnType<typeof vi.fn> {
  const pagination = { count: 2, page: 1, num_pages: 1, page_size: 30 };
  const user = (username: string) => ({ username, full_name: "", avatar_url: "" });
  const fetchMock = vi.fn(async (input, init) => {
    const url = String(input);
    if (init?.method === "POST") {
      return new Response(JSON.stringify(answer.body), { status: answer.status });
    }
    if (url.includes("/info")) {
      return new Response(JSON.stringify({ group: {
        cn: "infra", description: "", fas_url: "", fas_mailing_list: "", fas_discussion_url: "", fas_irc_channels: [],
        member_count: 2, is_member: true, is_sponsor: true, lead_usernames: [], required_agreements: [], unsigned_usernames: [], ...group,
      } }));
    }
    if (url.includes("/leaders")) {
      return new Response(JSON.stringify({ leaders: {
        items: [{ kind: "group", cn: "ops" }, { kind: "user", ...user("admin") }, { kind: "user", ...user("alice") }],
        pagination,
      } }));
    }
    return new Response(JSON.stringify({
      members: {
        q: new URL(url, "https://example.test").searchParams.get("q") ?? "",
        items: [{ ...user("alice"), is_leader: true }, { ...user("bob"), is_leader: false }],
        pagination: { ...pagination, page: Number(new URL(url, "https://example.test").searchParams.get("page") ?? 1) },
      },
      member_groups: { items: [{ cn: "child" }] },
    }));
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("GroupDetailPage viewers and actions", () => {
  beforeEach(() => {
    window.history.replaceState({}, "", "/group/infra/");
    document.body.innerHTML = "<span data-group-detail-member-count></span><div data-group-detail-header-actions></div>";
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    document.body.innerHTML = "";
  });

  async function mountPage() {
    const wrapper = mount(GroupDetailPage, { props: { bootstrap }, attachTo: document.body });
    await flushPromises();
    await flushPromises();
    return wrapper;
  }

  const posts = (fetchMock: ReturnType<typeof vi.fn>) =>
    fetchMock.mock.calls.filter(([, init]) => init?.method === "POST").map(([, init]) => JSON.parse(init.body as string));

  function card(wrapper: Awaited<ReturnType<typeof mountPage>>, username: string) {
    return wrapper.findAll(".widget-user").filter((widget) => widget.text().includes(username));
  }

  it("offers no management to a viewer who is no Team Lead", async () => {
    stubGroupApi({ is_sponsor: false });
    const wrapper = await mountPage();

    expect(wrapper.text()).toContain("child");
    expect(wrapper.findAll("button[aria-label]").map((button) => button.attributes("aria-label")))
      .not.toContainEqual(expect.stringMatching(/Team Lead|member/));
    expect(wrapper.find("form[data-member-user-form]").exists()).toBe(false);
    expect(wrapper.find("form[data-member-group-form]").exists()).toBe(false);
    expect(wrapper.find('a[href="/group/infra/edit/"]').exists()).toBe(false);
    expect(wrapper.text()).not.toContain("Stop being a Team Lead");
  });

  const everyWayToJoin = {
    lead_usernames: ["regular17"],
    fas_irc_channels: ["mattermost://channels/wiki"],
    fas_mailing_list: "wiki@lists.example.org",
    fas_discussion_url: "https://discourse.example.org/wiki",
  };

  it.each([
    [
      "leads and a chat",
      { lead_usernames: ["regular17"], fas_irc_channels: ["mattermost://channels/wiki"] },
      "Want to join? Team Leads add new members. Write to regular17, or say hello in ~wiki on chat.almalinux.org.",
    ],
    [
      "everything",
      { ...everyWayToJoin, lead_usernames: ["a", "b", "c"] },
      "Want to join? Team Leads add new members. Write to a, b or c, say hello in ~wiki on chat.almalinux.org, "
        + "email the mailing list, or ask on the discussion page.",
    ],
    ["no leads", { ...everyWayToJoin, lead_usernames: [], fas_irc_channels: [], fas_mailing_list: "" },
      "Want to join? Ask on the discussion page."],
    ["only leads", { lead_usernames: ["a", "b"] }, "Want to join? Team Leads add new members. Write to a or b."],
    ["nothing to link", { fas_irc_channels: ["not a channel"], fas_discussion_url: "javascript:alert(1)" }, null],
  ])("tells somebody outside the group how to join: %s", async (_name, group, sentence) => {
    stubGroupApi({ is_member: false, is_sponsor: false, ...group });
    const wrapper = await mountPage();

    const join = wrapper.find("[data-group-join]");
    expect(join.exists() ? join.text().replace(/\s+/g, " ") : null).toBe(sentence);
  });

  it("links each way to join", async () => {
    stubGroupApi({ is_member: false, is_sponsor: false, ...everyWayToJoin });
    const wrapper = await mountPage();

    expect(wrapper.findAll("[data-group-join] a").map((link) => link.attributes("href"))).toEqual([
      "/user/regular17/",
      "https://chat.almalinux.org/almalinux/channels/wiki",
      "mailto:wiki@lists.example.org",
      "https://discourse.example.org/wiki",
    ]);
  });

  it.each([["a member", true, false], ["a Team Lead who is no member", false, true]])("does not tell %s how to join", async (_case, is_member, is_sponsor) => {
    stubGroupApi({ is_member, is_sponsor, ...everyWayToJoin });
    const wrapper = await mountPage();

    expect(wrapper.find("[data-group-join]").exists()).toBe(false);
  });

  it("does not offer a Team Lead their own demotion", async () => {
    stubGroupApi();
    const wrapper = await mountPage();

    const [adminCard] = card(wrapper, "admin");
    const [aliceCard] = card(wrapper, "alice");
    expect(adminCard.find('button[aria-label="Remove Team Lead"]').exists()).toBe(false);
    expect(aliceCard.find('button[aria-label="Remove Team Lead"]').exists()).toBe(true);
  });

  const button = (label: string) => `button[aria-label="${label}"]`;

  it.each([
    ["leaving", () => headerButton(), "Leave group?", "Are you sure you want to leave this group?", { action: "leave" }],
    ["stopping as Team Lead", 'button[title="Remove your Team Lead role in this group"]', "Stop being a Team Lead?",
      "Are you sure you want to stop being a Team Lead for this group?", { action: "stop_sponsoring" }],
    ["removing a member", button("Remove member"), "Remove member?", "Remove alice from this group?",
      { action: "remove_member", username: "alice" }],
    ["promoting a member", button("Promote to Team Lead"), "Promote member to Team Lead?",
      "Promote bob to Team Lead for this group?", { action: "promote_member", username: "bob" }],
    ["demoting a Team Lead", '.widget-user button[aria-label="Remove Team Lead"]', "Demote Team Lead?",
      "Remove Team Lead access for alice?", { action: "demote_sponsor", username: "alice" }],
  ])("asks before %s, naming whom it affects", async (_name, target, title, question, body) => {
    const fetchMock = stubGroupApi();
    const wrapper = await mountPage();
    const click = async () => {
      if (typeof target === "string") {
        await wrapper.get(target).trigger("click");
      } else {
        target().click();
        await flushPromises();
      }
    };

    await click();
    expect(wrapper.get(".modal-title").text()).toBe(title);
    expect(wrapper.get(".modal-body").text()).toBe(question);

    await wrapper.findAll(".modal-footer button").find((item) => item.text() === "Cancel")!.trigger("click");
    expect(wrapper.find(".modal").exists()).toBe(false);
    expect(posts(fetchMock)).toEqual([]);

    await click();
    await wrapper.findAll(".modal-footer button").find((item) => item.text() === "Confirm")!.trigger("click");
    await flushPromises();
    expect(posts(fetchMock)).toEqual([body]);
    expect(wrapper.find(".modal").exists()).toBe(false);
  });

  function headerButton(): HTMLButtonElement {
    return document.querySelector<HTMLButtonElement>("[data-group-detail-header-actions] button")!;
  }

  const confirmOn = async (wrapper: Awaited<ReturnType<typeof mountPage>>, target: string) => {
    if (target === "leave") {
      headerButton().click();
      await flushPromises();
    } else {
      await wrapper.get(target).trigger("click");
    }
    await wrapper.findAll(".modal-footer button").find((item) => item.text() === "Confirm")!.trigger("click");
    await flushPromises();
  };
  const successes = (wrapper: Awaited<ReturnType<typeof mountPage>>) =>
    wrapper.findAll(".alert-success").map((alert) => alert.text());

  it.each([
    ["leave", "You have left the group."],
    ['button[title="Remove your Team Lead role in this group"]', "You are no longer a Team Lead of this group."],
    [button("Remove member"), "alice was removed from the group."],
    [button("Promote to Team Lead"), "bob is now a Team Lead."],
    ['.widget-user button[aria-label="Remove Team Lead"]', "alice is no longer a Team Lead."],
    [button("Remove member group"), "child was removed from the group."],
    [button("Promote group to Team Lead"), "child is now a Team Lead."],
    [`${button("Remove Team Lead")}[title="Remove Team Lead role from this group"]`, "ops is no longer a Team Lead."],
  ])("says what was done after %s", async (target, message) => {
    const scroll = watchScroll();
    stubGroupApi();
    const wrapper = await mountPage();

    await confirmOn(wrapper, target);

    expect(successes(wrapper)).toEqual([message]);
    const line = wrapper.get(".alert-success").element;
    expect(line.parentElement!.getAttribute("role")).toBe("status");
    expectBroughtIntoView(line, scroll);
  });

  it.each([
    ["data-member-user-form", "username", "carol", "carol was added to the group."],
    ["data-member-group-form", "group_name", "<b>qa</b>", "<b>qa</b> was added to the group."],
  ])("says whom the %s added", async (form, select, value, message) => {
    stubGroupApi();
    const wrapper = await mountPage();

    wrapper.findAllComponents(RemoteSelect).find((item) => item.props("name") === select)!.vm.$emit("change", { id: value });
    await wrapper.get(`form[${form}]`).trigger("submit");
    await flushPromises();

    expect(successes(wrapper)).toEqual([message]);
  });

  it("takes the last message back when the next action is refused", async () => {
    const working = stubGroupApi() as unknown as typeof fetch;
    let refuse = false;
    vi.stubGlobal("fetch", vi.fn(async (input, init) =>
      refuse && init?.method === "POST"
        ? new Response(JSON.stringify({ ok: false, error: "No." }), { status: 400 })
        : working(input, init)));
    const wrapper = await mountPage();
    await confirmOn(wrapper, button("Remove member"));

    refuse = true;
    await confirmOn(wrapper, button("Promote to Team Lead"));

    expect(successes(wrapper)).toEqual([]);
    expect(wrapper.get(".alert-danger").text()).toBe("No.");
  });

  it("shows why an action was refused and lets the viewer try again", async () => {
    const fetchMock = stubGroupApi({}, { body: { ok: false, error: "bob is already a Team Lead of this group." }, status: 400 });
    const wrapper = await mountPage();
    const loads = fetchMock.mock.calls.length;

    await wrapper.get('button[aria-label="Promote to Team Lead"]').trigger("click");
    await wrapper.findAll(".modal-footer button").find((item) => item.text() === "Confirm")!.trigger("click");
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("bob is already a Team Lead of this group.");
    expect(wrapper.get('button[aria-label="Promote to Team Lead"]').attributes("disabled")).toBeUndefined();
    // Nothing changed, so nothing is reloaded.
    expect(fetchMock).toHaveBeenCalledTimes(loads + 1);
  });

  it("marks unsigned agreements and the people who have not signed", async () => {
    stubGroupApi({
      required_agreements: [{ cn: "FPCA", signed: true }, { cn: "NDA 2", signed: false }],
      unsigned_usernames: ["alice"],
    });
    const wrapper = await mountPage();

    expect(wrapper.text()).toContain("FPCA (Signed)");
    expect(wrapper.get('a[href="/settings/?tab=agreements&agreement=NDA%202"]').text()).toBe("NDA 2 (Unsigned)");
    expect(wrapper.text()).not.toContain("FPCA (Unsigned)");
    expect(card(wrapper, "alice").map((widget) => widget.text().includes("Unsigned"))).toEqual([true, true]);
    expect(card(wrapper, "bob")[0].text()).not.toContain("Unsigned");
  });

  it("says which list could not be loaded and keeps the rest", async () => {
    const working = stubGroupApi() as unknown as typeof fetch;
    vi.stubGlobal("fetch", vi.fn(async (input, init) =>
      String(input).includes("/leaders") ? new Response("{}", { status: 500 }) : working(input, init)));
    const wrapper = await mountPage();

    expect(wrapper.text()).toContain("Unable to load team leads right now.");
    expect(wrapper.text()).toContain("bob");
  });

  it("searches members from the first page", async () => {
    window.history.replaceState({}, "", "/group/infra/?page=2");
    const fetchMock = stubGroupApi();
    const wrapper = await mountPage();

    await wrapper.get('input[name="q"]').setValue("bo");
    await wrapper.get('input[name="q"]').element.closest("form")!.dispatchEvent(new Event("submit", { cancelable: true }));
    await flushPromises();

    expect(fetchMock.mock.calls.at(-1)?.[0]).toBe("/api/v1/groups/infra/members?q=bo");
    expect(window.location.search).toBe("?q=bo");
  });
});
