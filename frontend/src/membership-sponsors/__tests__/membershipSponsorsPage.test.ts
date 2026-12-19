import { mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import MembershipSponsorsPage from "../MembershipSponsorsPage.vue";
import type { MembershipSponsorsBootstrap } from "../types";

function flushPromises(): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, 0);
  });
}

const bootstrap: MembershipSponsorsBootstrap = {
  apiUrl: "/api/v1/membership/sponsors",
  pageSize: 25,
  initialQ: "",
};

describe("MembershipSponsorsPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("loads and renders sponsor rows", async () => {
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          draw: 1,
          records_total: 1,
          records_filtered: 1,
          data: [
            {
              membership_id: 17,
              organization: {
                id: 42,
                name: "Sponsor Org",
              },
              representative: {
                username: "repuser",
                full_name: "Representative User",
              },
              sponsorship_level: "Gold Sponsor",
              dues_usd: 20000,
              dues_reason: null,
              days_left: 5,
              is_expiring_soon: true,
              expires_at: "2026-04-28T23:59:59+00:00",
            },
          ],
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipSponsorsPage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalled();
    expect(wrapper.text()).toContain("Sponsor Org");
    expect(wrapper.text()).toContain("Representative User (repuser)");
    expect(wrapper.text()).toContain("Gold Sponsor");
    expect(wrapper.text()).toContain("2026-04-28 (5 days left)");
    expect(wrapper.find('a[href="/organization/42/"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/user/repuser/"]').exists()).toBe(true);
  });

  it("uses the singular for one day left", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        return new Response(
          JSON.stringify({
            draw: 1,
            records_total: 1,
            records_filtered: 1,
            data: [
              {
                membership_id: 17,
                organization: { id: 42, name: "Sponsor Org" },
                representative: { username: "repuser", full_name: "Representative User" },
                sponsorship_level: "Gold Sponsor",
                dues_usd: 20000,
                dues_reason: null,
                days_left: 1,
                is_expiring_soon: true,
                expires_at: "2026-04-28T23:59:59+00:00",
              },
            ],
          }),
        );
      }),
    );

    const wrapper = mount(MembershipSponsorsPage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("2026-04-28 (1 day left)");
  });

  it("sends q to API, keeps URL state, and renders controls parity affordances", async () => {
    const historySpy = vi.spyOn(window.history, "replaceState");
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          draw: 1,
          records_total: 0,
          records_filtered: 0,
          data: [],
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipSponsorsPage, {
      props: {
        bootstrap: {
          ...bootstrap,
          initialQ: "old",
        },
      },
    });

    await flushPromises();
    await flushPromises();

    await wrapper.get('input[name="q"]').setValue("new");
    await wrapper.get('form[data-sponsors-search-form]').trigger("submit");
    await flushPromises();
    await flushPromises();

    const fetchCalls = (fetchMock.mock.calls as unknown as Array<[unknown, ...unknown[]]>).map(([url]) => String(url));
    expect(fetchCalls.some((url) => url.includes("q=new"))).toBe(true);

    const lastCall = historySpy.mock.calls.at(-1);
    expect(String(lastCall?.[2])).toContain("q=new");

    expect(wrapper.find('[data-export-copy]').exists()).toBe(true);
    // Copy still works where the Clipboard API is unavailable (non-HTTPS origins).
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined });
    const execCommand = vi.fn(() => true);
    Object.defineProperty(document, "execCommand", { configurable: true, value: execCommand });
    await wrapper.get("[data-export-copy]").trigger("click");
    await flushPromises();
    expect(execCommand).toHaveBeenCalledWith("copy");
    expect(wrapper.find('[data-export-csv]').exists()).toBe(true);
    expect(wrapper.find('[data-export-excel]').exists()).toBe(false);
    expect(wrapper.find('[data-export-pdf]').exists()).toBe(false);
    expect(wrapper.find('[data-export-print]').exists()).toBe(true);
    expect(wrapper.find('[data-colvis-toggle]').exists()).toBe(true);
  });

  it("drops the previous rows when a reload fails, so they can't pass for the new page", async () => {
    const sponsorRow = {
      membership_id: 17,
      organization: { id: 42, name: "Sponsor Org" },
      representative: { username: "", full_name: "" },
      sponsorship_level: "Gold Sponsor",
      dues_usd: 20000,
      dues_reason: null,
      days_left: 5,
      is_expiring_soon: false,
      expires_at: "2026-04-28T23:59:59+00:00",
    };
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ draw: 1, records_total: 1, records_filtered: 1, data: [sponsorRow] })))
      .mockResolvedValueOnce(new Response("<html>Server Error</html>", { status: 500 })));

    const wrapper = mount(MembershipSponsorsPage, { props: { bootstrap } });
    await flushPromises();
    expect(wrapper.text()).toContain("Sponsor Org");

    await wrapper.get('input[name="q"]').setValue("other");
    await wrapper.get("form[data-sponsors-search-form]").trigger("submit");
    await flushPromises();

    expect(wrapper.text()).toContain("Failed to load sponsors.");
    expect(wrapper.text()).not.toContain("Sponsor Org");
  });

  it("shows and exports the dues amount and adjustment reason", async () => {
    const sponsorRow = {
      organization: { id: 42, name: "Sponsor Org" },
      representative: { username: "", full_name: "" },
      sponsorship_level: "Gold Sponsor",
      days_left: 5,
      is_expiring_soon: false,
      expires_at: "2026-04-28T23:59:59+00:00",
    };
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      draw: 1,
      records_total: 2,
      records_filtered: 2,
      data: [
        { ...sponsorRow, membership_id: 1, dues_usd: 5000, dues_reason: "Hosting \"in-kind\"" },
        { ...sponsorRow, membership_id: 2, dues_usd: 20000, dues_reason: null },
      ],
    }))));
    // Copy shares the CSV builder with the file exports, and jsdom can't create blob URLs.
    const writeText = vi.fn(async () => {});
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });

    const wrapper = mount(MembershipSponsorsPage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    const headers = wrapper.findAll("thead th").map((th) => th.text());
    expect(headers.indexOf("Dues")).toBe(headers.indexOf("Sponsorship Level") + 1);
    const [discounted, fullPrice] = wrapper.findAll("[data-sponsor-dues]");
    expect(discounted.text()).toContain("$5,000");
    expect(discounted.get("[data-sponsor-dues-reason]").text()).toBe('Hosting "in-kind"');
    expect(fullPrice.text()).toBe("$20,000");
    expect(fullPrice.find("[data-sponsor-dues-reason]").exists()).toBe(false);

    await wrapper.get("[data-export-copy]").trigger("click");
    const lines = String(writeText.mock.calls[0]?.[0]).split("\n");
    expect(lines[0]).toBe('"Organization","Representative","Sponsorship Level","Amount (USD)","Amount Adjustment Reason","Expires"');
    expect(lines[1]).toBe('"Sponsor Org","-","Gold Sponsor","5000","Hosting ""in-kind""","2026-04-28 (5 days left)"');
    expect(lines[2]).toBe('"Sponsor Org","-","Gold Sponsor","20000","","2026-04-28 (5 days left)"');

    // A hidden Dues column leaves the table and the export.
    await wrapper.get("#sponsors-col-dues").trigger("change");
    expect(wrapper.find("[data-sponsor-dues]").exists()).toBe(false);
    await wrapper.get("[data-export-copy]").trigger("click");
    expect(String(writeText.mock.calls[1]?.[0]).split("\n")[0]).toBe('"Organization","Representative","Sponsorship Level","Expires"');
  });
});
