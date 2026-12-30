import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import UserProfileSummary from "../UserProfileSummary.vue";
import type { UserProfileSummaryBootstrap } from "../types";

const bootstrap = {
  full_name: "Alice User",
  username: "alice",
  email: "alice@example.com",
  avatar_url: "",
  viewer_is_membership_committee: true,
  country_code: "US",
  pronouns: "she/her",
  locale: "en_US",
  timezone_name: "UTC",
  irc_nicks: ["alice"],
  social_profiles: [
    {
      platform: "x",
      urls: ["https://x.com/alice"],
    },
  ],
  website_urls: ["https://example.com", "plain.example.test/path"],
  rss_urls: ["example.com/feed.xml"],
  rhbz_email: "alice@redhat.com",
  github_username: "alice",
  gitlab_username: "alice-gl",
  gpg_keys: ["ABC123"],
  ssh_keys: ["ssh-ed25519 AAAA"],
  is_self: true,
} as unknown as UserProfileSummaryBootstrap;

const chatConfig = {
  irc: { defaultServer: "irc.libera.chat" },
  matrix: { defaultServer: "matrix.org" },
  mattermost: { defaultServer: "chat.almalinux.org", defaultTeam: "almalinux" },
  matrixToArgs: "web-instance[element.io]=app.element.io",
};

describe("UserProfileSummary", () => {
  it("renders the profile identity and attributes", () => {
    const wrapper = mount(UserProfileSummary, {
      props: { bootstrap, chatConfig, currentTimeLabel: "Thursday 12:00:00", settingsProfileUrl: "/settings/?tab=profile" },
    });

    expect(wrapper.text()).toContain("Alice User");
    expect(wrapper.text()).toContain("alice@example.com");
    expect(wrapper.text()).toContain("United States");
    expect(wrapper.find('a[href="https://x.com/alice"]').exists()).toBe(true);
    expect(wrapper.text()).toContain("X (Twitter)");
    expect(wrapper.text()).toContain("@alice");
    expect(wrapper.find('a[href="https://example.com"]').text()).toBe("https://example.com");
    expect(wrapper.find('a[href="https://plain.example.test/path"]').text()).toBe("plain.example.test/path");
    expect(wrapper.find('a[href="https://example.com/feed.xml"]').text()).toBe("example.com/feed.xml");
  });

  it("links a nickname stored without a server, as the server stores the default network", () => {
    const wrapper = mount(UserProfileSummary, {
      props: {
        bootstrap: { ...bootstrap, irc_nicks: ["irc://alice"] } as UserProfileSummaryBootstrap,
        chatConfig,
        currentTimeLabel: "Thursday 12:00:00",
        settingsProfileUrl: "/settings/?tab=profile",
      },
    });

    expect(wrapper.find('a[href="irc://irc.libera.chat/alice,isnick"]').text()).toBe("alice");
    expect(wrapper.text()).not.toContain("irc://alice");
  });

  it("renders linked chat identities when values are parseable and plain text otherwise", () => {
    const wrapper = mount(UserProfileSummary, {
      props: {
        bootstrap: {
          ...bootstrap,
          irc_nicks: ["alice", "mattermost://alice", "bad value with spaces"],
        },
        chatConfig,
        currentTimeLabel: "Thursday 12:00:00",
        settingsProfileUrl: "/settings/?tab=profile",
      },
    });

    expect(wrapper.find('a[href="irc://irc.libera.chat/alice,isnick"]').text()).toBe("alice");
    expect(wrapper.find('a[href="https://chat.almalinux.org/almalinux/messages/@alice"]').text()).toBe("@alice");
    expect(wrapper.text()).toContain("bad value with spaces");
    expect(wrapper.find('a[href="bad value with spaces"]').exists()).toBe(false);
  });

  it("normalizes scheme-less links and leaves unsafe raw URLs as plain text", () => {
    const wrapper = mount(UserProfileSummary, {
      props: {
        bootstrap: {
          ...bootstrap,
          social_profiles: [
            {
              platform: "x",
              urls: ["//x.com/bob", "javascript://twitter.com/evil"],
            },
          ],
          website_urls: ["plain.example.test/path", "javascript:alert(1)"],
          rss_urls: ["feeds.example.com/rss", "ftp://example.com/feed.xml"],
        },
        chatConfig,
        currentTimeLabel: "Thursday 12:00:00",
        settingsProfileUrl: "/settings/?tab=profile",
      },
    });

    expect(wrapper.find('a[href="https://x.com/bob"]').text()).toBe("@bob");
    expect(wrapper.text()).toContain("@evil");
    expect(wrapper.find('a[href="javascript://twitter.com/evil"]').exists()).toBe(false);
    expect(wrapper.find('a[href="https://plain.example.test/path"]').text()).toBe("plain.example.test/path");
    expect(wrapper.text()).toContain("javascript:alert(1)");
    expect(wrapper.find('a[href="javascript:alert(1)"]').exists()).toBe(false);
    expect(wrapper.find('a[href="https://feeds.example.com/rss"]').text()).toBe("feeds.example.com/rss");
    expect(wrapper.text()).toContain("ftp://example.com/feed.xml");
    expect(wrapper.find('a[href="ftp://example.com/feed.xml"]').exists()).toBe(false);
  });

  it("renders Not provided for committee viewer when country_code is empty", () => {
    const wrapper = mount(UserProfileSummary, {
      props: {
        bootstrap: {
          ...bootstrap,
          country_code: "",
        },
        chatConfig,
        currentTimeLabel: "Thursday 12:00:00",
        settingsProfileUrl: "/settings/?tab=profile",
      },
    });

    expect(wrapper.text()).toContain("Not provided");
  });

  it("shows neither the country nor Edit Profile to another member", () => {
    const wrapper = mount(UserProfileSummary, {
      props: {
        bootstrap: { ...bootstrap, viewer_is_membership_committee: false, is_self: false },
        chatConfig,
        currentTimeLabel: "Thursday 12:00:00",
        settingsProfileUrl: "/settings/?tab=profile",
      },
    });

    expect(wrapper.text()).not.toContain("Country");
    expect(wrapper.text()).not.toContain("United States");
    expect(wrapper.text()).not.toContain("Edit profile");
  });

  it("shows the avatar, and no clock or time zone for a profile without one", () => {
    const wrapper = mount(UserProfileSummary, {
      props: {
        bootstrap: { ...bootstrap, avatar_url: "https://img.example.test/alice.png", timezone_name: "" },
        chatConfig,
        currentTimeLabel: "",
        settingsProfileUrl: "/settings/?tab=profile",
      },
    });

    expect(wrapper.findAll('img[src="https://img.example.test/alice.png"]')).toHaveLength(2);
    expect(wrapper.text()).not.toContain("Timezone");
    expect(wrapper.text()).not.toContain("Current time");
  });

  it.each([
    ["bluesky", "https://bsky.app/profile/@alice.example.org", "@alice.example.org"],
    ["bluesky", "https://carol.bsky.social", "@carol.bsky.social"],
    ["bluesky", "https://bsky.app/", "bsky.app"],
    ["mastodon", "https://fosstodon.org/@alice", "@alice@fosstodon.org"],
    ["mastodon", "https://mastodon.social/about", "mastodon.social"],
    ["x", "x.com/@alice", "@alice"],
    ["instagram", "https://instagram.com/", "instagram.com"],
    ["tiktok", "https://tiktok.com/@alice", "@alice"],
    ["reddit", "https://reddit.com/u/alice", "u/alice"],
    ["reddit", "https://reddit.com/user/alice", "u/alice"],
    ["reddit", "https://reddit.com/r/AlmaLinux", "r/AlmaLinux"],
    ["reddit", "https://reddit.com/u", "reddit.com"],
    ["signal", "https://signal.me/#p/abc", "signal.me"],
    // A host the server accepts and the browser cannot parse.
    ["signal", "my group.signal.group/abc", "Signal link"],
    ["x", "my page.x.com/alice", "my page.x.com/alice"],
    ["youtube", "https://youtube.com/@alice", "@alice"],
    ["youtube", "https://youtube.com/watch?v=1", "youtube.com"],
    ["linkedin", "https://linkedin.com/in/alice", "alice"],
    ["linkedin", "https://linkedin.com/company/alma", "linkedin.com"],
    ["facebook", "https://facebook.com/alice", "facebook.com"],
  ])("names a %s link %s as %s", (platform, url, shown) => {
    const wrapper = mount(UserProfileSummary, {
      props: {
        bootstrap: {
          ...bootstrap,
          irc_nicks: [],
          github_username: "",
          gitlab_username: "",
          website_urls: [],
          rss_urls: [],
          social_profiles: [{ platform, urls: [url] }],
        },
        chatConfig,
        currentTimeLabel: "",
        settingsProfileUrl: "/settings/?tab=profile",
      },
    });

    expect(wrapper.get("#user_attributes .font-monospace").text()).toBe(shown);
  });
});