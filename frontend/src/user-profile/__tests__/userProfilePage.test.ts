import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { expectBroughtIntoView, watchScroll } from "../../shared/__tests__/confirmationSupport";
import UserProfileMembershipPanel from "../UserProfileMembershipPanel.vue";
import UserProfilePage from "../UserProfilePage.vue";
import type { UserProfileBootstrap, UserProfileResponse } from "../types";

const bootstrap: UserProfileBootstrap = {
  apiUrl: "/api/v1/users/alice/profile/detail",
  chatConfig: {
    irc: { defaultServer: "irc.libera.chat" },
    matrix: { defaultServer: "matrix.org" },
    mattermost: { defaultServer: "chat.almalinux.org", defaultTeam: "almalinux" },
    matrixToArgs: "web-instance[element.io]=app.element.io",
  },
  settingsProfileUrl: "/settings/?tab=profile",
  settingsCountryCodeUrl: "/settings/?tab=profile&highlight=country_code",
  settingsEmailsUrl: "/settings/?tab=emails",
  membershipHistoryUrlTemplate: "/membership/log/__username__/?username=__username__",
  membershipRequestUrl: "/membership/request/",
  membershipManagement: {
    updateUrlTemplate: "/api/v1/membership/__membership_id__/update",
    terminateUrlTemplate: "/api/v1/membership/__membership_id__/terminate",
  },
  membershipNotes: null,
  agreementsUrlTemplate: "/settings/?tab=agreements&agreement=__agreement_cn__",
  agreementDetailUrlTemplate: "/agreements/__agreement_cn__/",
  groupsUrl: "/groups/",
};

function makePayload(overrides: Partial<UserProfileResponse> = {}): UserProfileResponse {
  const payload: UserProfileResponse = {
    summary: {
      full_name: "Alice User",
      username: "alice",
      email: "alice@example.test",
      avatar_url: "",
      viewer_is_membership_committee: false,
      country_code: "",
      pronouns: "she/her",
      locale: "en_US",
      timezone_name: "UTC",
      irc_nicks: ["alice"],
      social_profiles: [],
      website_urls: [],
      rss_urls: [],
      rhbz_email: "",
      github_username: "alice",
      gitlab_username: "",
      gpg_keys: [],
      ssh_keys: [],
      is_self: true,
    },
    groups: {
      username: "alice",
      groups: [{ cn: "infra", role: "member" }],
      agreements: ["Code of Conduct"],
      missing_agreements: [],
      is_self: true,
    },
    membership: {
      show_card: true,
      username: "alice",
      can_view_history: true,
      can_request_any: true,
      is_owner: true,
      entries: [
        {
          kind: "membership",
          key: "membership-individual",
          id: 5,
          request_id: null,
          membership_type: { name: "Individual", code: "individual", description: "", annual_dues_usd: 0 },
          created_at: "2024-01-15T12:00:00Z",
          expires_at: "2027-01-15T12:00:00Z",
          is_expiring_soon: false,
          can_renew: false,
          renewal_membership_type_code: "",
          can_request_tier_change: false,
          tier_change_membership_type_code: "",
          can_manage: false,
        },
      ],
      pending_entries: [],
    },
    account_setup: {
      required_actions: [{ id: "country-code-missing-alert" }],
      required_is_rfi: false,
      recommended_actions: [],
    },
  };

  return {
    ...payload,
    ...overrides,
  };
}

function stubProfileFetch(payload: UserProfileResponse) {
  const fetchMock = vi.fn(async () => {
    return new Response(JSON.stringify(payload));
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("UserProfilePage", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    vi.useRealTimers();
    localStorage.clear();
  });

  it("loads the REST payload and renders profile sections", async () => {
    const fetchMock = stubProfileFetch(makePayload());

    const wrapper = mount(UserProfilePage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledWith("/api/v1/users/alice/profile/detail", expect.objectContaining({ credentials: "same-origin" }));
    expect(wrapper.text()).toContain("Alice User");
    expect(wrapper.text()).toContain("alice@example.test");
    expect(wrapper.text()).toContain("Individual");
    expect(wrapper.text()).toContain("infra");
    expect(wrapper.text()).toContain("Choose country");
    expect(wrapper.find('a[href="/settings/?tab=profile"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/membership/log/alice/?username=alice"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/membership/request/"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/group/infra/"]').exists()).toBe(true);
  });

  it("names the browser tab after the person it shows", async () => {
    document.title = "alice - Astra";
    stubProfileFetch(makePayload());

    mount(UserProfilePage, {
      props: { bootstrap },
    });

    await vi.waitFor(() => expect(document.title).toBe("Alice User - Astra"));
  });

  it("shows a saved membership change and reloads the profile", async () => {
    const fetchMock = stubProfileFetch(makePayload());
    const scroll = watchScroll();
    const wrapper = mount(UserProfilePage, {
      attachTo: document.body,
      props: { bootstrap },
    });
    await flushPromises();
    expect(fetchMock).toHaveBeenCalledTimes(1);

    wrapper.getComponent(UserProfileMembershipPanel).vm.$emit("membershipChanged", "Membership terminated.");
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(2);
    const line = wrapper.get('[data-test="user-profile-action-message"]');
    expect(line.text()).toBe("Membership terminated.");
    expectBroughtIntoView(line.element, scroll);
    wrapper.unmount();
  });

  it("renders the fuller account setup alert copy for required and recommended actions", async () => {
    stubProfileFetch(
      makePayload({
        account_setup: {
          required_actions: [
            { id: "coc-not-signed-alert", agreement_cn: "community-code-of-conduct" },
            { id: "country-code-missing-alert" },
            { id: "email-blacklisted-alert" },
            { id: "membership-action-required-alert", request_id: 42 },
            { id: "sponsorship-action-required-alert", request_id: 43 },
          ],
          required_is_rfi: true,
          recommended_actions: [{ id: "membership-request-recommended-alert" }],
        },
      }),
    );

    const wrapper = mount(UserProfilePage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("Read and sign the Community Code of Conduct.");
    expect(wrapper.text()).toContain("Review and sign");
    expect(wrapper.text()).toContain("Tell us which country you live in.");
    expect(wrapper.text()).toContain("Choose country");
    expect(wrapper.text()).toContain("We're having trouble delivering your emails: your address may have bounced or been marked as spam");
    expect(wrapper.text()).toContain("Update your email address");
    expect(wrapper.text()).toContain("Help us review your membership request");
    expect(wrapper.text()).toContain("Help us review your sponsorship request");
    expect(wrapper.text()).toContain("Add details");
    expect(wrapper.text()).toContain("Become a member and vote in AlmaLinux elections.");
    expect(wrapper.text()).toContain("Request membership");
  });

  it.each([
    ["Before you can request a membership", [{ id: "coc-not-signed-alert", agreement_cn: "coc" }, { id: "country-code-missing-alert" }]],
    ["Action required", [{ id: "country-code-missing-alert" }, { id: "email-blacklisted-alert" }]],
  ] as const)("heads the required steps %j only when that is true of all of them", async (heading, required_actions) => {
    stubProfileFetch(
      makePayload({ account_setup: { required_actions: [...required_actions], required_is_rfi: false, recommended_actions: [] } }),
    );

    const wrapper = mount(UserProfilePage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.text()).toContain(heading);
  });

  it("hides the recommended alert when it was previously dismissed", async () => {
    localStorage.setItem("astra:profile-recommended-dismissed:alice", "1");
    stubProfileFetch(
      makePayload({
        account_setup: {
          required_actions: [],
          required_is_rfi: false,
          recommended_actions: [{ id: "membership-request-recommended-alert" }],
        },
      }),
    );

    const wrapper = mount(UserProfilePage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.find("#account-setup-recommended-alert").exists()).toBe(false);
  });

  it("remembers a dismissed recommendation for the next visit", async () => {
    stubProfileFetch(
      makePayload({
        account_setup: {
          required_actions: [],
          required_is_rfi: false,
          recommended_actions: [{ id: "membership-request-recommended-alert" }],
        },
      }),
    );
    const wrapper = mount(UserProfilePage, { props: { bootstrap } });
    await flushPromises();

    await wrapper.get('#account-setup-recommended-alert button[aria-label="Close"]').trigger("click");

    expect(wrapper.find("#account-setup-recommended-alert").exists()).toBe(false);
    const nextVisit = mount(UserProfilePage, { props: { bootstrap } });
    await flushPromises();
    expect(nextVisit.text()).toContain("Alice User");
    expect(nextVisit.find("#account-setup-recommended-alert").exists()).toBe(false);
  });

  it("still shows and dismisses the recommendation when the browser refuses storage", async () => {
    vi.stubGlobal("localStorage", {
      getItem: () => { throw new DOMException("denied", "SecurityError"); },
      setItem: () => { throw new DOMException("full", "QuotaExceededError"); },
      clear: () => {},
    });
    stubProfileFetch(
      makePayload({
        account_setup: {
          required_actions: [],
          required_is_rfi: false,
          recommended_actions: [{ id: "membership-request-recommended-alert" }],
        },
      }),
    );
    const wrapper = mount(UserProfilePage, { props: { bootstrap } });
    await flushPromises();

    await wrapper.get('#account-setup-recommended-alert button[aria-label="Close"]').trigger("click");

    expect(wrapper.find("#account-setup-recommended-alert").exists()).toBe(false);
    expect(wrapper.text()).toContain("Alice User");
  });

  it("says that the profile cannot be loaded", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ error: "boom" }), { status: 500 })));

    const wrapper = mount(UserProfilePage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.text()).toBe("Unable to load profile right now.");
  });

  it("leaves the clock blank for a time zone the browser does not know", async () => {
    stubProfileFetch(makePayload({ summary: { ...makePayload().summary, timezone_name: "Factory" } }));

    const wrapper = mount(UserProfilePage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.text()).toContain("Alice User");
    expect(wrapper.get("#user-time").text()).toBe("");
  });

  it("preserves the fixed-format timezone clock from the REST payload timezone", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-04-30T12:34:56Z"));
    stubProfileFetch(
      makePayload({
        summary: {
          ...makePayload().summary,
          timezone_name: "UTC",
        },
      }),
    );

    const wrapper = mount(UserProfilePage, {
      props: { bootstrap },
    });

    await Promise.resolve();
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(1);

    expect(wrapper.find("#user-time").text()).toBe("Thursday 12:34:56");
  });
});