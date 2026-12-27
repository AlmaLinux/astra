import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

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

  it("shows the recursive group member count in the header instead of the current direct-members page count", async () => {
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
              fas_irc_channels: [],
              member_count: 3,
              is_member: true,
              is_sponsor: true,
              required_agreements: [],
              unsigned_usernames: [],
            },
          }),
        );
      }
      if (url.includes("/leaders")) {
        return new Response(JSON.stringify({ leaders: { items: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 30 } } }));
      }
      return new Response(
        JSON.stringify({
          members: {
            q: "",
            items: [{ username: "alice", full_name: "Alice Example", avatar_url: "/avatars/alice.png", is_leader: false }],
            pagination: {
              count: 1,
              page: 1,
              num_pages: 1,
              page_size: 30,
            },
          },
          member_groups: {
            items: [{ cn: "ops" }],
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

    expect(headerText("data-group-detail-member-count")).toBe("3 members");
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

  it("renders shared user widget grids for team leads and members", async () => {
    const fetchMock = vi.fn(async (input) => {
      const url = String(input);
      if (url.includes("/info")) {
        return new Response(JSON.stringify({ group: { cn: "infra", description: "Infrastructure", fas_url: "", fas_mailing_list: "", fas_discussion_url: "", fas_irc_channels: [], member_count: 2, is_member: true, is_sponsor: true, sponsor_groups: [], required_agreements: [], unsigned_usernames: ["bob"] } }));
      }
      if (url.includes("/leaders")) {
        return new Response(JSON.stringify({ leaders: { items: [{ kind: "user", username: "alice", full_name: "Alice Example", avatar_url: "/avatars/alice.png" }], pagination: { count: 1, page: 1, num_pages: 1, page_size: 30 } } }));
      }
      return new Response(JSON.stringify({ members: { q: "", items: [{ username: "alice", full_name: "Alice Example", avatar_url: "/avatars/alice.png", is_leader: true }, { username: "bob", full_name: "Bob Example", avatar_url: "/avatars/bob.png", is_leader: false }], pagination: { count: 2, page: 1, num_pages: 1, page_size: 30 } } }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(GroupDetailPage, {
      props: {
        bootstrap: {
          ...bootstrap,
          currentUsername: "admin",
        },
      },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.findAll(".widget-user").length).toBeGreaterThanOrEqual(3);
    expect(wrapper.find("table").exists()).toBe(false);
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

  it("stacks nested group action buttons so they remain visibly accessible", async () => {
    const fetchMock = vi.fn(async (input) => {
      const url = String(input);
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

    const memberGroupButtons = wrapper.findAll('button[aria-label="Remove member group"], button[aria-label="Promote group to Team Lead"]');
    expect(memberGroupButtons).toHaveLength(3);

    const childMemberCard = memberGroupButtons
      .map((button) => button.element.closest(".position-relative"))
      .find((card) => card?.textContent?.includes("child-member"));
    expect(childMemberCard).toBeTruthy();

    const childMemberActions = Array.from(childMemberCard?.querySelectorAll("button") || []);
    expect(childMemberActions).toHaveLength(2);
    expect(childMemberActions[0]?.getAttribute("style")).not.toBe(childMemberActions[1]?.getAttribute("style"));
    expect(childMemberActions.every((button) => button.classList.contains("position-absolute"))).toBe(true);
  });
});
