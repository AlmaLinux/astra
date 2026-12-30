import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import MembershipManageModal from "../../shared/components/MembershipManageModal.vue";
import UserProfileMembershipPanel from "../UserProfileMembershipPanel.vue";
import type { UserProfileMembershipSection } from "../types";

const membershipManagement = {
  updateUrlTemplate: "/api/v1/membership/__membership_id__/update",
  terminateUrlTemplate: "/api/v1/membership/__membership_id__/terminate",
};

// Viewers who may not read the committee's notes get no notes bootstrap.
const membershipNotesDisabled = null;

function makeMembershipSection(overrides: Partial<UserProfileMembershipSection> = {}): UserProfileMembershipSection {
  return {
    show_card: true,
    username: "alice",
    can_view_history: true,
    can_request_any: true,
    is_owner: true,
    entries: [
      {
        kind: "membership",
        key: "membership-individual",
        request_id: 11,
        membership_type: { name: "Individual", code: "individual", description: "", annual_dues_usd: 0 },
        created_at: "2024-01-15T12:00:00Z",
        expires_at: "2026-04-30T00:00:00Z",
        is_expiring_soon: true,
        can_renew: true,
        renewal_membership_type_code: "individual",
        can_request_tier_change: true,
        tier_change_membership_type_code: "individual_plus",
        can_manage: false,
      },
    ],
    pending_entries: [],
    ...overrides,
  } as UserProfileMembershipSection;
}

function mountPanel(overrides: Partial<UserProfileMembershipSection>) {
  return mount(UserProfileMembershipPanel, {
    props: {
      membership: makeMembershipSection({ entries: [], ...overrides }),
      timezoneName: "UTC",
      membershipHistoryUrlTemplate: "/membership/log/__username__/?username=__username__",
      membershipRequestUrl: "/membership/request/",
      membershipManagement,
      membershipNotes: membershipNotesDisabled,
    },
  });
}

describe("UserProfileMembershipPanel", () => {
  it("offers a membership request only to an owner who may make one", () => {
    const requestLinks = (overrides: Partial<UserProfileMembershipSection>) => {
      const wrapper = mountPanel(overrides);
      expect(wrapper.text()).toContain("No memberships yet.");
      return wrapper.findAll('a[href="/membership/request/"]').length;
    };

    // The card's button and the line under "No memberships yet".
    expect(requestLinks({})).toBe(2);
    expect(requestLinks({ can_request_any: false })).toBe(0);
    expect(requestLinks({ is_owner: false })).toBe(0);
  });

  // Anyone else who sees the requests here is the committee.
  it.each([
    [true, "pending", "Under review"],
    [true, "on_hold", "Action required"],
    [false, "pending", "Pending"],
    [false, "on_hold", "On hold"],
  ])("words a waiting request for its reader (owner: %s, %s)", (is_owner, status, label) => {
    const wrapper = mountPanel({
      is_owner,
      pending_entries: [{
        kind: "pending",
        key: "pending-17",
        request_id: 17,
        status,
        organization_name: "",
        membership_type: { name: "Mirror", code: "mirror", description: "", annual_dues_usd: 0 },
      }],
    });

    expect(wrapper.get("a.alx-status-badge").text()).toBe(label);
  });

  it("shows an organization's renewal with the membership it replaces, not as a second one", () => {
    const gold = { name: "Gold Sponsor Member", code: "gold", description: "", annual_dues_usd: 20000 };
    const wrapper = mountPanel({
      pending_entries: [{
        kind: "pending",
        key: "pending-17",
        request_id: 17,
        status: "pending",
        organization_name: "Acme",
        membership_type: gold,
        replaces_membership_type_code: "gold",
        replaced_membership: { membership_type: gold, expires_at: "2027-03-01T00:00:00Z" },
        dues: { default_usd: 20000, current_usd: 5000 },
      }],
    });

    const text = wrapper.text();
    expect(text).toContain("Gold Sponsor Member");
    expect(text).toContain("Organization: Acme");
    expect(text).toContain("Until Mar 1, 2027");
    expect(wrapper.get('[data-membership-request="17"]').text()).toContain("Renewal for another year");
    expect(wrapper.get('[data-membership-request="17"]').text()).toContain("keeps the $5,000 dues");
    expect(text).not.toContain("Annual dues");
  });

  it("shows no history link without the capability, and no card for a private profile", () => {
    const noHistory = mountPanel({ can_view_history: false });
    expect(noHistory.text()).toContain("No memberships yet.");
    expect(noHistory.text()).not.toContain("History");

    expect(mountPanel({ show_card: false }).text()).toBe("");
  });

  it("derives renewal and tier-change links from the shell-owned membership request URL", () => {
    const wrapper = mount(UserProfileMembershipPanel, {
      props: {
        membership: makeMembershipSection(),
        timezoneName: "UTC",
        membershipHistoryUrlTemplate: "/membership/log/__username__/?username=__username__",
        membershipRequestUrl: "/membership/request/",
        membershipManagement,
        membershipNotes: membershipNotesDisabled,
      },
    });

    // Renewal re-requests the held tier; tier change targets a different one.
    const renewalLink = wrapper.findAll("a").find((link) => link.text() === "Request renewal");
    expect(renewalLink?.attributes("href")).toBe("/membership/request/?membership_type=individual");
    const tierChangeLink = wrapper.findAll("a").find((link) => link.text() === "Change tier");
    expect(tierChangeLink?.attributes("href")).toBe("/membership/request/?membership_type=individual_plus");
  });

  it("hides renewal and tier-change buttons when the payload capabilities are false", () => {
    const wrapper = mount(UserProfileMembershipPanel, {
      props: {
        membership: makeMembershipSection({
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
        }),
        timezoneName: "UTC",
        membershipHistoryUrlTemplate: "/membership/log/__username__/?username=__username__",
        membershipRequestUrl: "/membership/request/",
        membershipManagement,
        membershipNotes: membershipNotesDisabled,
      },
    });

    expect(wrapper.text()).not.toContain("Request renewal");
    expect(wrapper.text()).not.toContain("Change tier");
  });

  it("derives the pending badge label and classes from raw status", () => {
    const wrapper = mount(UserProfileMembershipPanel, {
      props: {
        membership: makeMembershipSection({
          entries: [],
          pending_entries: [
            {
              kind: "pending",
              key: "pending-42",
              membership_type: { name: "Individual", code: "individual", description: "Pending individual membership", annual_dues_usd: 0 },
              request_id: 42,
              status: "on_hold",
              organization_name: "Acme Org",
            },
          ],
        }),
        timezoneName: "UTC",
        membershipHistoryUrlTemplate: "/membership/log/__username__/?username=__username__",
        membershipRequestUrl: "/membership/request/",
        membershipManagement,
        membershipNotes: membershipNotesDisabled,
      },
    });

    expect(wrapper.text()).toContain("Action required");
    expect(wrapper.find(".membership-action-required.alx-status-badge--action").exists()).toBe(true);
  });

  it("preserves higher-precision urgent expiration text including timezone", async () => {
    const wrapper = mount(UserProfileMembershipPanel, {
      props: {
        membership: makeMembershipSection({
          entries: [
            {
              kind: "membership",
              key: "membership-individual",
              id: 5,
              request_id: 11,
              membership_type: { name: "Individual", code: "individual", description: "", annual_dues_usd: 0 },
              created_at: "2024-01-15T12:00:00Z",
              expires_at: "2026-04-30T00:00:00Z",
              is_expiring_soon: true,
              can_renew: true,
        renewal_membership_type_code: "individual",
              can_request_tier_change: true,
        tier_change_membership_type_code: "individual_plus",
              can_manage: true,
            },
          ],
        }),
        timezoneName: "UTC",
        membershipHistoryUrlTemplate: "/membership/log/__username__/?username=__username__",
        membershipRequestUrl: "/membership/request/",
        membershipManagement,
        membershipNotes: membershipNotesDisabled,
      },
    });

    expect(wrapper.text()).toContain("Expires Apr 30, 2026, 00:00 (UTC)");
    await wrapper.get('button[title="Edit or terminate this membership"]').trigger("click");
    expect(wrapper.text()).toContain("Current expiration: Apr 30, 2026, 00:00 (UTC)");
  });

  it("builds management and notes wiring from the shell bootstrap instead of the API payload", async () => {
    const wrapper = mount(UserProfileMembershipPanel, {
      props: {
        membership: makeMembershipSection({
          entries: [
            {
              kind: "membership",
              key: "membership-individual",
              id: 5,
              request_id: 11,
              membership_type: { name: "Individual", code: "individual", description: "", annual_dues_usd: 0 },
              created_at: "2024-01-15T12:00:00Z",
              expires_at: "2026-04-30T00:00:00Z",
              is_expiring_soon: true,
              can_renew: true,
        renewal_membership_type_code: "individual",
              can_request_tier_change: true,
        tier_change_membership_type_code: "individual_plus",
              can_manage: true,
            },
          ],
        }) as unknown as UserProfileMembershipSection,
        timezoneName: "UTC",
        membershipHistoryUrlTemplate: "/membership/log/__username__/?username=__username__",
        membershipRequestUrl: "/membership/request/",
        membershipManagement,
        membershipNotes: {
          summaryUrl: "/api/v1/membership-notes/aggregate/summary/?target_type=user&target=alice",
          detailUrl: "/api/v1/membership-notes/aggregate/?target_type=user&target=alice",
          addUrl: "/api/v1/membership-notes/aggregate/add/",
          canWrite: true,
          targetType: "user",
          target: "alice",
        },
      } as never,
      global: {
        stubs: {
          MembershipNotesCard: {
            template: '<div data-test="notes-card"></div>',
          },
        },
      },
    });

    expect(wrapper.text()).toContain("Edit membership");
    expect(wrapper.text()).not.toContain("Edit expiration");
    expect(wrapper.find("[data-bs-toggle]").exists()).toBe(false);
    expect(wrapper.find('[data-manage-form="update"]').exists()).toBe(false);

    await wrapper.get('button[title="Edit or terminate this membership"]').trigger("click");
    const modal = wrapper.getComponent(MembershipManageModal);
    expect(modal.props("updateUrl")).toBe("/api/v1/membership/5/update");
    expect(modal.props("terminateUrl")).toBe("/api/v1/membership/5/terminate");
    // Individual memberships have no dues to change.
    expect(wrapper.find('input[name="dues_usd"]').exists()).toBe(false);
    await wrapper.get('[data-terminate-action="open"]').trigger("click");
    const terminate = wrapper.get('[data-manage-form="terminate"] button[type="submit"]');
    expect(terminate.element.parentElement?.getAttribute("title")).toBe("Type the username to confirm first.");
    expect(wrapper.find('[data-test="notes-card"]').exists()).toBe(true);

    modal.vm.$emit("done", "Membership updated.");
    await wrapper.vm.$nextTick();
    expect(wrapper.findComponent(MembershipManageModal).exists()).toBe(false);
    expect(wrapper.emitted("membershipChanged")).toEqual([["Membership updated."]]);

    await wrapper.get('button[title="Edit or terminate this membership"]').trigger("click");
    wrapper.getComponent(MembershipManageModal).vm.$emit("close");
    await wrapper.vm.$nextTick();
    expect(wrapper.findComponent(MembershipManageModal).exists()).toBe(false);
  });
});