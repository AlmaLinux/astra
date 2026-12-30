import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { expectBroughtIntoView, watchScroll } from "../../shared/__tests__/confirmationSupport";
import MembershipNotesCard from "../../membership-requests/components/MembershipNotesCard.vue";
import OrganizationDetailPage from "../OrganizationDetailPage.vue";
import type { OrganizationDetailBootstrap } from "../types";

const bootstrap: OrganizationDetailBootstrap = {
  apiUrl: "/api/v1/organizations/1/detail",
  sendMailUrlTemplate: "/email-tools/send-mail/?type=manual&to=__email__",
  membershipRequestUrl: "/organization/1/membership/request/",
  membershipHistoryUrl: "/membership/log/org/1/",
  membershipCommitteeEmail: "committee@example.com",
  membershipUpdateUrlTemplate: "/api/v1/membership/__membership_id__/update",
  membershipTerminateUrlTemplate: "/api/v1/membership/__membership_id__/terminate",
  sponsorshipInvoiceRegenerateUrlTemplate: "/api/v1/organizations/1/sponsorship/__membership_type_code__/invoice/regenerate",
  membershipNotes: {
    summaryUrl: "/summary",
    detailUrl: "/detail",
    addUrl: "/add",
    canWrite: false,
  },
};

describe("OrganizationDetailPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders active and pending membership metadata with the shared card shell", async () => {
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          organization: {
            id: 1,
            name: "Acme Org",
            status: "active",
            is_representative: true,
            website: "https://example.com",
            logo_url: "",
            memberships: [
              {
                request_id: null,
                kind: "membership" as const,
                key: "membership-gold",
                membership_type: {
                  name: "Gold Sponsor Member",
                  code: "gold",
                  description: "Annual sponsorship tier",
                },
                created_at: "2024-01-15T12:00:00Z",
                expires_at: "2026-04-30T00:00:00Z",
                is_expiring_soon: true,
                can_request_tier_change: false,
                tier_change_membership_type_code: "",
                can_manage: false,
              },
            ],
            pending_memberships: [
              {
                kind: "pending" as const,
                key: "pending-17",
                request_id: 17,
                organization_name: "",
                status: "pending",
                membership_type: {
                  name: "Silver Sponsor Member",
                  code: "silver",
                  description: "Pending sponsor tier",
                },
              },
            ],
            representative: { username: "alice", full_name: "Alice Example" },
            contact_groups: [{ key: "business", name: "Business Person", email: "biz@example.com", phone: "" }],
            address: { street: "", city: "Durham", state: "", postal_code: "", country_code: "US" },
          },
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(OrganizationDetailPage, {
      props: { bootstrap },
      global: {
        stubs: {
          MembershipNotesCard: {
            props: ["targetType", "target"],
            template: '<div data-test="notes-card">notes</div>',
          },
        },
      },
    });

    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalled();
    expect(wrapper.find("[data-membership-card-root]").exists()).toBe(true);
    expect(wrapper.text()).toContain("Member since Jan 15, 2024");
    expect(wrapper.text()).toContain("Expires Apr 30, 2026");
    expect(wrapper.text()).toContain("Request #17");
    expect(wrapper.text()).toContain("Pending sponsor tier");
    expect(wrapper.text()).toContain("Under review");
    // The status badge links to the request, as on the user profile.
    expect(wrapper.find('a.membership-under-review.alx-status-badge--review[href="/membership/request/17/"]').exists()).toBe(true);
  });

  it("preserves representative action-required copy for on-hold pending sponsorships", async () => {
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          organization: {
            id: 1,
            name: "Acme Org",
            status: "active",
            is_representative: true,
            website: "https://example.com",
            logo_url: "",
            memberships: [],
            pending_memberships: [
              {
                kind: "pending" as const,
                key: "pending-17",
                request_id: 17,
                organization_name: "",
                status: "on_hold",
                membership_type: {
                  name: "Silver Sponsor Member",
                  code: "silver",
                  description: "Pending sponsor tier",
                },
              },
            ],
            representative: { username: "alice", full_name: "Alice Example" },
            contact_groups: [],
            address: { street: "", city: "Durham", state: "", postal_code: "", country_code: "US" },
          },
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(OrganizationDetailPage, {
      props: { bootstrap },
      global: {
        stubs: {
          MembershipNotesCard: {
            props: ["targetType", "target"],
            template: '<div data-test="notes-card">notes</div>',
          },
        },
      },
    });

    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalled();
    expect(wrapper.text()).toContain("Action required");
    expect(wrapper.find(".membership-action-required.alx-status-badge--action").exists()).toBe(true);
  });

  it("renders on-hold copy for non-representative viewers", async () => {
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          organization: {
            id: 1,
            name: "Acme Org",
            status: "active",
            is_representative: false,
            website: "https://example.com",
            logo_url: "",
            memberships: [],
            pending_memberships: [
              {
                kind: "pending" as const,
                key: "pending-17",
                request_id: 17,
                organization_name: "",
                status: "on_hold",
                membership_type: {
                  name: "Silver Sponsor Member",
                  code: "silver",
                  description: "Pending sponsor tier",
                },
              },
            ],
            representative: { username: "alice", full_name: "Alice Example" },
            contact_groups: [],
            address: { street: "", city: "Durham", state: "", postal_code: "", country_code: "US" },
          },
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(OrganizationDetailPage, {
      props: { bootstrap },
      global: {
        stubs: {
          MembershipNotesCard: {
            props: ["targetType", "target"],
            template: '<div data-test="notes-card">notes</div>',
          },
        },
      },
    });

    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalled();
    expect(wrapper.text()).toContain("On hold");
    expect(wrapper.text()).not.toContain("Action required");
    expect(wrapper.find(".membership-action-required.alx-status-badge--action").exists()).toBe(true);
  });

  it("renders tier-change and expiration-management controls for active sponsorships", async () => {
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          organization: {
            id: 1,
            name: "Acme Org",
            status: "active",
            website: "https://example.com",
            logo_url: "",
            memberships: [
              {
                request_id: null,
                kind: "membership" as const,
                key: "membership-gold",
                membership_type: {
                  name: "Gold Sponsor Member",
                  code: "gold",
                  description: "Annual sponsorship tier",
                },
                created_at: "2024-01-15T12:00:00Z",
                expires_at: "2026-04-30T00:00:00Z",
                is_expiring_soon: false,
                can_request_tier_change: true,
                tier_change_membership_type_code: "ruby",
                can_manage: true,
                id: 7,
              },
            ],
            pending_memberships: [],
            representative: { username: "alice", full_name: "Alice Example" },
            contact_groups: [{ key: "business", name: "Business Person", email: "biz@example.com", phone: "" }],
            address: { street: "", city: "Durham", state: "", postal_code: "", country_code: "US" },
          },
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(OrganizationDetailPage, {
      props: { bootstrap },
      global: {
        stubs: {
          MembershipNotesCard: {
            props: ["targetType", "target"],
            template: '<div data-test="notes-card">notes</div>',
          },
        },
      },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.find('a[href="/organization/1/membership/request/?membership_type=ruby"]').exists()).toBe(true);
    expect(wrapper.text()).toContain("Change tier");
    expect(wrapper.text()).toContain("Edit membership");
    expect(wrapper.text()).not.toContain("Edit expiration");
    // The dialog only exists while open.
    expect(wrapper.find("#sponsorship-expiry-modal-gold").exists()).toBe(false);

    await wrapper.get('[data-membership-actions="committee"] button').trigger("click");

    const expiryReason = wrapper.get('#sponsorship-expiry-modal-gold [data-manage-form="update"] textarea[name="expiration_reason"]');
    expect(expiryReason.attributes("required")).toBeUndefined();
    await wrapper.get('[data-terminate-action="open"]').trigger("click");
    const terminate = wrapper.get("#sponsorship-expiry-modal-gold-terminate-submit");
    expect(terminate.attributes("disabled")).toBeDefined();
    expect(terminate.element.parentElement?.getAttribute("title")).toBe("Type the organization name to confirm first.");
    await wrapper.get("#sponsorship-expiry-modal-gold-terminate-confirm-input").setValue("acme org");
    await wrapper.get('#sponsorship-expiry-modal-gold textarea[name="reason"]').setValue("Unpaid.");
    expect(terminate.attributes("disabled")).toBeUndefined();
    expect(terminate.element.parentElement?.getAttribute("title")).toBe("End this membership now");
    expect((wrapper.get("#sponsorship-expiry-modal-gold-expires-on").element as HTMLInputElement).value).toBe("2026-04-30");
    expect(wrapper.text()).toContain("Manage membership: Gold Sponsor Member for Acme Org");

    await wrapper.get('#sponsorship-expiry-modal-gold button[aria-label="Close"]').trigger("click");
    expect(wrapper.find("#sponsorship-expiry-modal-gold").exists()).toBe(false);
  });

  it("renders the renewal CTA for an expiring sponsorship the viewer may request", async () => {
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          organization: {
            id: 1,
            name: "Acme Org",
            status: "active",
            is_representative: true,
            website: "https://example.com",
            logo_url: "",
            memberships: [
              {
                request_id: null,
                kind: "membership" as const,
                key: "membership-gold",
                membership_type: {
                  name: "Gold Sponsor Member",
                  code: "gold",
                  description: "Annual sponsorship tier",
                },
                created_at: "2024-01-15T12:00:00Z",
                expires_at: "2026-04-30T00:00:00Z",
                is_expiring_soon: true,
                can_renew: true,
                renewal_membership_type_code: "gold",
                can_request_tier_change: true,
                tier_change_membership_type_code: "ruby",
                can_manage: false,
              },
            ],
            pending_memberships: [],
            representative: { username: "alice", full_name: "Alice Example" },
            contact_groups: [],
            address: { street: "", city: "Durham", state: "", postal_code: "", country_code: "US" },
          },
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(OrganizationDetailPage, {
      props: { bootstrap },
      global: {
        stubs: {
          MembershipNotesCard: {
            props: ["targetType", "target"],
            template: '<div data-test="notes-card">notes</div>',
          },
        },
      },
    });

    await flushPromises();
    await flushPromises();

    const renewalLink = wrapper.findAll("a").find((link) => link.text() === "Request renewal");
    expect(renewalLink?.attributes("href")).toBe("/organization/1/membership/request/?membership_type=gold");
    // Renewal targets the held tier; the tier-change CTA still points at a different tier.
    expect(wrapper.find('a[href="/organization/1/membership/request/?membership_type=ruby"]').exists()).toBe(true);
  });

  it("omits the renewal CTA when the backend withholds can_renew", async () => {
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          organization: {
            id: 1,
            name: "Acme Org",
            status: "active",
            is_representative: false,
            website: "https://example.com",
            logo_url: "",
            memberships: [
              {
                request_id: null,
                kind: "membership" as const,
                key: "membership-gold",
                membership_type: {
                  name: "Gold Sponsor Member",
                  code: "gold",
                  description: "Annual sponsorship tier",
                },
                created_at: "2024-01-15T12:00:00Z",
                expires_at: "2026-04-30T00:00:00Z",
                is_expiring_soon: true,
                can_renew: false,
                renewal_membership_type_code: "",
                can_request_tier_change: false,
                tier_change_membership_type_code: "",
                can_manage: false,
              },
            ],
            pending_memberships: [],
            representative: { username: "alice", full_name: "Alice Example" },
            contact_groups: [],
            address: { street: "", city: "Durham", state: "", postal_code: "", country_code: "US" },
          },
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(OrganizationDetailPage, {
      props: { bootstrap },
      global: {
        stubs: {
          MembershipNotesCard: {
            props: ["targetType", "target"],
            template: '<div data-test="notes-card">notes</div>',
          },
        },
      },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("Expires Apr 30, 2026");
    expect(wrapper.text()).not.toContain("Request renewal");
  });

  it("renders the membership card header actions for a privileged representative", async () => {
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          organization: {
            id: 1,
            name: "Acme Org",
            status: "active",
            is_representative: true,
            website: "",
            logo_url: "",
            can_view_history: true,
            can_request_any: true,
            can_request_membership: true,
            memberships: [],
            pending_memberships: [],
            representative: { username: "alice", full_name: "Alice Example" },
            contact_groups: [],
            address: { street: "", city: "Durham", state: "", postal_code: "", country_code: "US" },
          },
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(OrganizationDetailPage, {
      props: { bootstrap },
      global: {
        stubs: {
          MembershipNotesCard: {
            props: ["targetType", "target"],
            template: '<div data-test="notes-card">notes</div>',
          },
        },
      },
    });

    await flushPromises();
    await flushPromises();

    const historyLink = wrapper.findAll("a").find((link) => link.text() === "History");
    expect(historyLink?.attributes("href")).toBe("/membership/log/org/1/");
    const requestLink = wrapper.findAll("a").find((link) => link.text() === "Request membership");
    expect(requestLink?.attributes("href")).toBe("/organization/1/membership/request/");
  });

  it("omits the membership card header actions when the backend withholds them", async () => {
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          organization: {
            id: 1,
            name: "Acme Org",
            status: "active",
            is_representative: false,
            website: "",
            logo_url: "",
            can_view_history: false,
            can_request_any: false,
            can_request_membership: false,
            memberships: [],
            pending_memberships: [],
            representative: { username: "alice", full_name: "Alice Example" },
            contact_groups: [],
            address: { street: "", city: "Durham", state: "", postal_code: "", country_code: "US" },
          },
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(OrganizationDetailPage, {
      props: { bootstrap },
      global: {
        stubs: {
          MembershipNotesCard: {
            props: ["targetType", "target"],
            template: '<div data-test="notes-card">notes</div>',
          },
        },
      },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.findAll("a").some((link) => link.text() === "History")).toBe(false);
    expect(wrapper.findAll("a").some((link) => link.text() === "Request membership")).toBe(false);
  });

  it("loads and renders organization summary details", async () => {
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          organization: {
            id: 1,
            name: "Acme Org",
            status: "active",
            website: "https://example.com",
            logo_url: "",
            memberships: [{ request_id: null,
                kind: "membership" as const,
                key: "membership-gold", membership_type: { name: "Gold Sponsor Member", code: "gold", description: "" }, created_at: null, expires_at: "2027-01-15T12:00:00Z", is_expiring_soon: false, can_request_tier_change: false, tier_change_membership_type_code: "", can_manage: false }],
            pending_memberships: [],
            representative: { username: "alice", full_name: "Alice Example" },
            contact_groups: [{ key: "business", name: "Business Person", email: "biz@example.com", phone: "" }],
            address: { street: "", city: "Durham", state: "", postal_code: "", country_code: "US" },
          },
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(OrganizationDetailPage, {
      props: { bootstrap },
      global: {
        stubs: {
          MembershipNotesCard: {
            props: ["targetType", "target"],
            template: '<div data-test="notes-card">{{ targetType }}:{{ target }}</div>',
          },
        },
      },
    });

    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalled();
    expect(wrapper.text()).toContain("Acme Org");
    expect(wrapper.text()).toContain("Gold Sponsor Member");
    expect(wrapper.text()).toContain("Alice Example");
    expect(wrapper.find('a[href="/user/alice/"]').exists()).toBe(true);
    const contactTabs = wrapper.findAll("button.nav-link");
    await contactTabs[1]!.trigger("click");
    expect(wrapper.text()).toContain("biz@example.com");
    expect(wrapper.text()).toContain("Durham");
    expect(wrapper.find('[data-test="notes-card"]').text()).toBe("org:1");
    const emailLink = wrapper.findAll("a").find((link) => link.text() === "biz@example.com");
    expect(emailLink?.attributes("href")).toBe("/email-tools/send-mail/?type=manual&to=biz%40example.com");
    expect(wrapper.find('a[href="/organization/1/edit/"]').exists()).toBe(false);
  });

  // The page's header, above the title, is where the server leaves room for the confirmation.
  let confirmationSlot: HTMLElement;
  beforeEach(() => {
    confirmationSlot = document.createElement("div");
    confirmationSlot.setAttribute("data-organization-detail-confirmation", "");
    document.body.append(confirmationSlot);
  });
  afterEach(() => {
    confirmationSlot.remove();
  });
  const confirmation = () => confirmationSlot.querySelector('[data-test="organization-action-message"]');

  function mountWithOrganization(organization: Record<string, unknown>, bootstrapOverrides: Partial<OrganizationDetailBootstrap> = {}) {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({
        organization: {
          id: 1,
          name: "Acme Org",
          status: "active",
          website: "",
          logo_url: "",
          pending_memberships: [],
          representative: { username: "alice", full_name: "Alice Example" },
          contact_groups: [],
          address: { street: "", city: "", state: "", postal_code: "", country_code: "" },
          billing_notes: "",
          ...organization,
        },
      }))),
    );
    return mount(OrganizationDetailPage, {
      props: { bootstrap: { ...bootstrap, ...bootstrapOverrides } },
      global: {
        stubs: {
          MembershipNotesCard: { template: "<div />" },
        },
      },
    });
  }

  // Anyone else who sees the requests here is the committee.
  it.each([
    [true, "pending", "Under review"],
    [true, "on_hold", "Action required"],
    [false, "pending", "Pending"],
    [false, "on_hold", "On hold"],
  ])("words a waiting request for its reader (representative: %s, %s)", async (is_representative, status, label) => {
    const request = {
      kind: "pending",
      key: "pending-17",
      request_id: 17,
      status,
      organization_name: "",
      membership_type: { name: "Silver Sponsor Member", code: "silver", description: "", annual_dues_usd: 0 },
    };
    const wrapper = mountWithOrganization({ is_representative, memberships: [], pending_memberships: [request] });
    await flushPromises();
    await flushPromises();

    expect(wrapper.get("a.alx-status-badge").text()).toBe(label);
  });

  it.each([
    ["US", ["Durham", "United States"]],
    ["XX", ["Durham", "XX"]],
    ["", ["Durham"]],
  ])("names the address's country (code %j)", async (countryCode, lines) => {
    const wrapper = mountWithOrganization({
      memberships: [],
      address: { street: "", city: "Durham", state: "", postal_code: "", country_code: countryCode },
    });
    await flushPromises();
    await flushPromises();

    expect(wrapper.findAll("address div").map((line) => line.text())).toEqual(lines);
  });

  it("says what an unclaimed organization has not provided, and shows no notes to a viewer without them", async () => {
    const wrapper = mountWithOrganization(
      { status: "unclaimed", memberships: [], representative: { username: "", full_name: "" } },
      { membershipNotes: null },
    );
    await flushPromises();

    expect(wrapper.get(".ribbon").text()).toBe("Unclaimed");
    expect(wrapper.find(".organization-hero-logo img").exists()).toBe(false);
    expect(wrapper.findAll("dd").map((value) => value.text())).toEqual(["Not provided.", "Not provided."]);
    expect(wrapper.find('a[href^="/user/"]').exists()).toBe(false);
    expect(wrapper.text()).toContain("No address provided.");
    expect(wrapper.text()).not.toContain("Billing notes");
    expect(wrapper.text()).toContain("No membership selected");
    expect(wrapper.findComponent(MembershipNotesCard).exists()).toBe(false);
  });

  it("shows the logo, full address, billing notes and each contact", async () => {
    const wrapper = mountWithOrganization({
      logo_url: "/media/acme.png",
      memberships: [],
      address: { street: "1 Main St", city: "Durham", state: "NC", postal_code: "27701", country_code: "US" },
      billing_notes: "PO 42",
      contact_groups: [{ key: "technical", name: "", email: "", phone: "" }],
    });
    await flushPromises();

    expect(wrapper.get(".organization-hero-logo img").attributes("src")).toBe("/media/acme.png");
    expect(wrapper.findAll("address div").map((line) => line.text())).toEqual(["1 Main St", "Durham, NC, 27701", "United States"]);
    expect(wrapper.text()).toContain("PO 42");
    expect(wrapper.find(".ribbon").exists()).toBe(false);

    const [representativeTab, technicalTab] = wrapper.findAll("button.nav-link");
    await technicalTab!.trigger("click");
    expect(technicalTab!.text()).toBe("Technical");
    expect(wrapper.findAll("dd").map((value) => value.text())).toEqual(["Not provided.", "Not provided.", "Not provided."]);
    await representativeTab!.trigger("click");
    expect(wrapper.findAll("dd").map((value) => value.text())).toEqual(["Alice Example", "alice"]);
  });

  it("says that the organization cannot be loaded", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("<html>Server Error</html>", { status: 500 })));

    const wrapper = mount(OrganizationDetailPage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.text()).toBe("Unable to load organization details right now.");
  });

  it("links contact emails with mailto: for viewers who cannot use Send Mail", async () => {
    const wrapper = mountWithOrganization(
      { memberships: [], contact_groups: [{ key: "business", name: "Business Person", email: "biz@example.com", phone: "" }] },
      { sendMailUrlTemplate: "" },
    );
    await flushPromises();
    await flushPromises();

    await wrapper.findAll("button.nav-link")[1]!.trigger("click");
    const emailLink = wrapper.findAll("a").find((link) => link.text() === "biz@example.com");
    expect(emailLink?.attributes("href")).toBe("mailto:biz@example.com");
  });

  function goldMembership(invoice: { number: string; organization_id: number | null; available: boolean } | null) {
    return {
      request_id: null,
      kind: "membership" as const,
      key: "membership-gold",
      id: 7,
      membership_type: { name: "Gold Sponsor Member", code: "gold", description: "", annual_dues_usd: 20000 },
      created_at: null,
      expires_at: "2026-11-18T23:59:59Z",
      is_expiring_soon: true,
      can_renew: false,
      renewal_membership_type_code: "",
      can_request_tier_change: false,
      tier_change_membership_type_code: "",
      can_manage: false,
      invoice,
      dues_usd: 20000,
    };
  }

  it("shows a sponsor's annual dues next to the membership", async () => {
    for (const [dues_usd, expected] of [
      [20000, "Annual dues: $20,000"],
      [null, "Annual dues: $20,000"],
      [5000, "Annual dues: $5,000 (discounted from $20,000)"],
      [0, "In-kind sponsor: dues waived"],
    ] as const) {
      const wrapper = mountWithOrganization({ memberships: [{ ...goldMembership(null), dues_usd }] });
      await flushPromises();
      await flushPromises();
      expect(wrapper.find('[data-membership-dues="gold"]').text()).toBe(expected);
    }
  });

  it("tells only the representative what that means and how to hand the organization over", async () => {
    for (const is_representative of [true, false]) {
      const wrapper = mountWithOrganization({ is_representative, memberships: [] });
      await flushPromises();
      await flushPromises();

      const note = wrapper.find("[data-representative-note]");
      expect(note.exists()).toBe(is_representative);
      if (is_representative) {
        expect(note.text()).toBe(
          "You vote and sign for this organization. To hand this over to a colleague, write to the Membership Committee with their username.",
        );
        expect(note.get("a").attributes("href")).toBe("mailto:committee@example.com");
      }
    }
  });

  it("shows a request about a held membership with it, not as a second one", async () => {
    const gold = { name: "Gold Sponsor Member", code: "gold", description: "Gold tier", annual_dues_usd: 20000 };
    const platinum = { name: "Platinum Sponsor Member", code: "platinum", description: "", annual_dues_usd: 100000 };

    for (const [membership_type, dues, expected] of [
      [gold, { default_usd: 20000, current_usd: 5000 },
        ["Renewal for another year", "Request #9, keeps the $5,000 dues if the committee confirms the agreement"]],
      [gold, { default_usd: 20000, current_usd: 0 },
        ["Renewal for another year", "Request #9, keeps the dues waived if the committee confirms the agreement"]],
      [gold, { default_usd: 20000, current_usd: null }, ["Renewal for another year", "Request #9, $20,000"]],
      [gold, null, ["Renewal for another year", "Request #9"]],
      [platinum, { default_usd: 100000, current_usd: null }, ["Change to Platinum Sponsor Member", "Request #9, $100,000"]],
    ] as const) {
      const wrapper = mountWithOrganization({
        is_representative: true,
        memberships: [{ ...goldMembership(null), membership_type: gold, dues_usd: 5000 }],
        pending_memberships: [{
          kind: "pending",
          key: "pending-9",
          request_id: 9,
          status: "pending",
          organization_name: "",
          membership_type,
          replaces_membership_type_code: "gold",
          dues,
        }],
      });

      await flushPromises();
      await flushPromises();

      const request = wrapper.get('[data-membership-request="9"]');
      expect([request.get(".fw-bold").text(), request.get(".text-muted").text()]).toEqual(expected);
      expect(request.get("a.alx-status-badge--review").text()).toBe("Under review");
      expect(request.get(".text-muted a").attributes("href")).toBe("/membership/request/9/");
      // The held membership and its request: nothing that reads as a second membership.
      expect(wrapper.text().split("Request #9").length - 1).toBe(1);
      expect(wrapper.text().split("Annual dues").length - 1).toBe(1);
      expect(wrapper.text()).not.toContain("No membership selected");
    }
  });

  it("states the dues once, on their own line, instead of in the tier description", async () => {
    const wrapper = mountWithOrganization({
      memberships: [{
        ...goldMembership(null),
        membership_type: { name: "Gold Sponsor Member", code: "gold", description: "Gold tier", annual_dues_usd: 20000 },
      }],
      pending_memberships: [{
        request_id: 9,
        kind: "pending",
        key: "pending-9",
        status: "pending",
        membership_type: { name: "Platinum Sponsor Member", code: "platinum", description: "Platinum tier", annual_dues_usd: 100000 },
      }],
    });

    await flushPromises();
    await flushPromises();

    const rows = wrapper.findAll("li.list-group-item");
    const active = rows.find((item) => item.text().includes("Gold Sponsor Member"))!;
    const pending = rows.find((item) => item.text().includes("Platinum Sponsor Member"))!;
    expect(active.text()).toContain("Gold tier");
    expect(pending.text()).toContain("Platinum tier");
    expect(pending.text()).toContain("Annual dues: $100,000");
    for (const row of [active, pending]) {
      expect(row.text()).not.toContain("USD");
      expect(row.text().split("Annual dues").length - 1).toBe(1);
    }
  });

  it("lets the committee change a sponsor's dues alongside the expiration in the manage dialog", async () => {
    const wrapper = mountWithOrganization({ memberships: [{ ...goldMembership(null), can_manage: true, dues_usd: 5000 }] });

    await flushPromises();
    await flushPromises();
    await wrapper.get('[data-membership-actions="committee"] button').trigger("click");

    const form = wrapper.get('#sponsorship-expiry-modal-gold [data-manage-form="update"]');
    expect((form.get('input[name="expires_on"]').element as HTMLInputElement).value).toBe("2026-11-18");
    expect((form.get('input[name="dues_usd"]').element as HTMLInputElement).value).toBe("5000");
    expect(form.text()).toContain("Leave empty to charge the standard price of $20,000");
  });

  it("saves the manage dialog through the API, then reloads and confirms", async () => {
    const membership = { ...goldMembership(null), can_manage: true, dues_usd: 5000 };
    const wrapper = mountWithOrganization({ memberships: [membership] });
    await flushPromises();
    await flushPromises();
    const loadFetch = vi.mocked(fetch);
    const callsBeforeSave = loadFetch.mock.calls.length;
    const scroll = watchScroll();

    await wrapper.get('[data-membership-actions="committee"] button').trigger("click");
    loadFetch.mockImplementationOnce(async () => new Response(JSON.stringify({ ok: true, changed: true })));
    const form = wrapper.get('#sponsorship-expiry-modal-gold [data-manage-form="update"]');
    await form.get('input[name="expires_on"]').setValue("2027-01-31");
    await form.trigger("submit");
    await flushPromises();
    await flushPromises();

    expect(loadFetch.mock.calls[callsBeforeSave][0]).toBe("/api/v1/membership/7/update");
    // Then the page reloads its data.
    expect(loadFetch.mock.calls[callsBeforeSave + 1][0]).toBe(bootstrap.apiUrl);
    expect(wrapper.find("#sponsorship-expiry-modal-gold").exists()).toBe(false);
    expect(confirmation()?.textContent?.trim()).toBe("Sponsorship updated.");
    expectBroughtIntoView(confirmation()!, scroll);
  });

  it("has no dues form for tiers without dues", async () => {
    const wrapper = mountWithOrganization({
      memberships: [{
        ...goldMembership(null),
        can_manage: true,
        membership_type: { name: "Community", code: "community", description: "", annual_dues_usd: 0 },
        dues_usd: 0,
      }],
    });

    await flushPromises();
    await flushPromises();
    await wrapper.get('[data-membership-actions="committee"] button').trigger("click");

    expect(wrapper.find('[data-manage-form="update"]').exists()).toBe(true);
    expect(wrapper.find('input[name="dues_usd"]').exists()).toBe(false);
    expect(wrapper.find('[data-membership-dues="community"]').exists()).toBe(false);
  });

  it("renders the invoice download link and a confirmed regenerate dialog", async () => {
    const wrapper = mountWithOrganization({
      memberships: [goldMembership({ number: "0001-2026-318305", organization_id: 1, available: true })],
    });

    await flushPromises();
    await flushPromises();

    const download = wrapper.find('a[href="/organization/1/invoice/0001-2026-318305/"]');
    expect(download.exists()).toBe(true);
    expect(download.text()).toBe("Download invoice 0001-2026-318305");

    const trigger = wrapper.get('[data-invoice-action="open"]');
    expect(trigger.text()).toBe("Regenerate invoice");
    expect(wrapper.find("#sponsorship-invoice-modal-gold").exists()).toBe(false);
    await trigger.trigger("click");
    const modal = wrapper.get("#sponsorship-invoice-modal-gold");
    expect(modal.classes()).toEqual(expect.arrayContaining(["modal", "d-block"]));
    expect(modal.find("form").exists()).toBe(false);

    await modal.get('button[aria-label="Close"]').trigger("click");
    expect(wrapper.find("#sponsorship-invoice-modal-gold").exists()).toBe(false);
  });

  it("regenerates the invoice through the API, then reloads and confirms", async () => {
    const wrapper = mountWithOrganization({ memberships: [goldMembership({ number: "0001-2026-318305", organization_id: 1, available: false })] });
    await flushPromises();
    await flushPromises();
    const fetchMock = vi.mocked(fetch);
    const callsBefore = fetchMock.mock.calls.length;

    await wrapper.get('[data-invoice-action="open"]').trigger("click");
    fetchMock.mockImplementationOnce(async () => new Response(JSON.stringify({ ok: true })));
    await wrapper.get('[data-test="confirm-invoice"]').trigger("click");
    await flushPromises();
    await flushPromises();

    const [url, init] = fetchMock.mock.calls[callsBefore] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/organizations/1/sponsorship/gold/invoice/regenerate");
    expect(init.method).toBe("POST");
    expect((init.headers as Record<string, string>)["X-CSRFToken"]).toBe("csrf-token");
    expect(fetchMock.mock.calls[callsBefore + 1][0]).toBe(bootstrap.apiUrl);
    expect(wrapper.find("#sponsorship-invoice-modal-gold").exists()).toBe(false);
    expect(confirmation()?.textContent?.trim()).toBe("Invoice generated.");
  });

  it("shows why an invoice regeneration failed", async () => {
    const wrapper = mountWithOrganization({ memberships: [goldMembership({ number: "0001-2026-318305", organization_id: 1, available: false })] });
    await flushPromises();
    await flushPromises();

    await wrapper.get('[data-invoice-action="open"]').trigger("click");
    vi.mocked(fetch).mockImplementationOnce(async () => new Response(
      JSON.stringify({ ok: false, error: "Too many invoice regenerations. Please try again later." }),
      { status: 429 },
    ));
    await wrapper.get('[data-test="confirm-invoice"]').trigger("click");
    await flushPromises();

    expect(wrapper.get("#sponsorship-invoice-modal-gold .alert-danger").text()).toBe("Too many invoice regenerations. Please try again later.");
    expect(confirmation()).toBeNull();
  });

  it("offers to generate the invoice when none is stored yet", async () => {
    const wrapper = mountWithOrganization({ memberships: [goldMembership({ number: "0001-2026-318305", organization_id: 1, available: false })] });

    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).not.toContain("Download invoice");
    expect(wrapper.text()).not.toContain("0001-2026-318305");
    expect(wrapper.get('[data-invoice-action="open"]').text()).toBe("Generate invoice");
  });

  it("omits invoice controls when the backend withholds the invoice", async () => {
    const wrapper = mountWithOrganization({ memberships: [goldMembership(null)] });

    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).not.toContain("invoice");
    expect(wrapper.find("#sponsorship-invoice-modal-gold").exists()).toBe(false);
  });

  it("renders billing notes with the organization information", async () => {
    const wrapper = mountWithOrganization({ memberships: [], billing_notes: "PO: 70001165892" });

    await flushPromises();
    await flushPromises();

    expect(wrapper.find(".organization-info-card").text()).toContain("PO: 70001165892");
  });

  it("omits the committee action row for viewers who cannot manage the membership", async () => {
    const wrapper = mountWithOrganization({
      memberships: [{ ...goldMembership({ number: "0001-2026-318305", organization_id: null, available: false }), can_renew: true, renewal_membership_type_code: "gold" }],
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.find('[data-membership-actions="representative"]').text()).toContain("Request renewal");
    expect(wrapper.find('[data-membership-actions="committee"]').exists()).toBe(false);
  });
});
