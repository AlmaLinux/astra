import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import MembershipSponsorsPage from "../MembershipSponsorsPage.vue";
import type { MembershipSponsorsBootstrap } from "../types";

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
          pagination: { count: 1, page: 1, num_pages: 1, page_size: 25 },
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
    expect(wrapper.text()).toContain("Apr 28, 2026 (5 days left)");
    expect(wrapper.find('a[href="/organization/42/"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/user/repuser/"]').exists()).toBe(true);
  });

  it("sends q to API, keeps URL state, and renders controls parity affordances", async () => {
    const historySpy = vi.spyOn(window.history, "replaceState");
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          pagination: { count: 0, page: 1, num_pages: 1, page_size: 25 },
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
    const print = vi.fn();
    vi.stubGlobal("print", print);
    await wrapper.get("[data-export-print]").trigger("click");
    expect(print).toHaveBeenCalledOnce();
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
      .mockResolvedValueOnce(new Response(JSON.stringify({ data: [sponsorRow], pagination: { count: 1, page: 1, num_pages: 1, page_size: 25 } })))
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
      pagination: { count: 2, page: 1, num_pages: 1, page_size: 25 },
      data: [
        { ...sponsorRow, membership_id: 1, dues_usd: 5000, dues_reason: "Hosting \"in-kind\"" },
        { ...sponsorRow, membership_id: 2, dues_usd: 20000, dues_reason: null },
      ],
    }))));
    // Copy shares the CSV builder with the file exports, and jsdom can't create blob URLs.
    const writeText = vi.fn(async (_text: string) => {});
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });

    const wrapper = mount(MembershipSponsorsPage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    const headers = wrapper.findAll("thead th").map((th) => th.text());
    expect(headers.indexOf("Dues")).toBe(headers.indexOf("Sponsorship level") + 1);
    const [discounted, fullPrice] = wrapper.findAll("[data-sponsor-dues]");
    expect(discounted.text()).toContain("$5,000");
    expect(discounted.get("[data-sponsor-dues-reason]").text()).toBe('Hosting "in-kind"');
    expect(fullPrice.text()).toBe("$20,000");
    expect(fullPrice.find("[data-sponsor-dues-reason]").exists()).toBe(false);
    // The page writes the date in the UI's style; the file below keeps the ISO day.
    expect(wrapper.get("tbody tr").text()).toContain("Apr 28, 2026 (5 days left)");

    await wrapper.get("[data-export-copy]").trigger("click");
    await flushPromises();
    const lines = String(writeText.mock.calls[0]?.[0]).split("\n");
    expect(lines[0]).toBe('"Organization","Representative","Sponsorship level","Amount (USD)","Amount adjustment reason","Expires"');
    expect(lines[1]).toBe('"Sponsor Org","","Gold Sponsor","5000","Hosting ""in-kind""","2026-04-28 (5 days left)"');
    expect(lines[2]).toBe('"Sponsor Org","","Gold Sponsor","20000","","2026-04-28 (5 days left)"');

    // A hidden Dues column leaves the table and the export.
    await wrapper.get("#sponsors-col-dues").trigger("change");
    expect(wrapper.find("[data-sponsor-dues]").exists()).toBe(false);
    await wrapper.get("[data-export-copy]").trigger("click");
    await flushPromises();
    expect(String(writeText.mock.calls[1]?.[0]).split("\n")[0]).toBe('"Organization","Representative","Sponsorship level","Expires"');
  });

  describe("export of every sponsor", () => {
    // Earlier searches leave their q in the jsdom URL, which the page reads on mount.
    beforeEach(() => {
      window.history.replaceState(null, "", "/");
    });

    function sponsorRow(id: number, overrides: Record<string, unknown> = {}) {
      return {
        membership_id: id,
        organization: { id, name: `Sponsor ${id}` },
        representative: { username: "", full_name: "" },
        sponsorship_level: "Gold Sponsor",
        dues_usd: 20000,
        dues_reason: null,
        days_left: 5,
        is_expiring_soon: false,
        expires_at: "2026-04-28T23:59:59+00:00",
        ...overrides,
      };
    }

    // Serves `allRows` the way membership_sponsors_api pages them.
    function stubSponsorsApi(allRows: ReturnType<typeof sponsorRow>[]) {
      const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
        const params = new URL(String(input), "http://localhost").searchParams;
        const page = Number(params.get("page"));
        const pageSize = Number(params.get("page_size"));
        return new Response(
          JSON.stringify({
            data: allRows.slice((page - 1) * pageSize, page * pageSize),
            pagination: { count: allRows.length, page, num_pages: Math.ceil(allRows.length / pageSize), page_size: pageSize },
          }),
        );
      });
      vi.stubGlobal("fetch", fetchMock);
      return fetchMock;
    }

    function stubClipboard() {
      const writeText = vi.fn(async (_text: string) => {});
      Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
      return writeText;
    }

    it("copies every page of the matching sponsors, not just the visible one", async () => {
      const fetchMock = stubSponsorsApi(Array.from({ length: 230 }, (_, index) => sponsorRow(index + 1)));
      const writeText = stubClipboard();
      const wrapper = mount(MembershipSponsorsPage, { props: { bootstrap: { ...bootstrap, initialQ: "gold" } } });
      await flushPromises();
      await flushPromises();
      expect(wrapper.findAll("tbody tr")).toHaveLength(25);

      await wrapper.get("[data-export-copy]").trigger("click");
      await flushPromises();
      await flushPromises();

      const lines = String(writeText.mock.calls[0]?.[0]).split("\n");
      expect(lines).toHaveLength(231);
      expect(lines[1]).toContain('"Sponsor 1"');
      expect(lines[230]).toContain('"Sponsor 230"');
      const exportCalls = fetchMock.mock.calls
        .map(([url]) => new URL(String(url), "http://localhost").searchParams)
        .filter((params) => params.get("page_size") === "100");
      expect(exportCalls.map((params) => params.get("page"))).toEqual(["1", "2", "3"]);
      expect(exportCalls.every((params) => params.get("q") === "gold")).toBe(true);
    });

    it("downloads every sponsor as CSV", async () => {
      stubSponsorsApi(Array.from({ length: 30 }, (_, index) => sponsorRow(index + 1)));
      let blob: Blob | null = null;
      URL.createObjectURL = vi.fn((object: Blob | MediaSource) => {
        blob = object as Blob;
        return "blob:sponsors";
      });
      URL.revokeObjectURL = vi.fn();
      vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
      const wrapper = mount(MembershipSponsorsPage, { props: { bootstrap } });
      await flushPromises();
      await flushPromises();

      await wrapper.get("[data-export-csv]").trigger("click");
      await flushPromises();
      await flushPromises();

      expect(blob).not.toBeNull();
      const text = await new Promise<string>((resolve) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result));
        reader.readAsText(blob!);
      });
      expect(text.split("\n")).toHaveLength(31);
    });

    it("neutralises spreadsheet formulas in organization names, representatives and dues reasons", async () => {
      stubSponsorsApi([
        sponsorRow(1, {
          organization: { id: 1, name: "=1+1" },
          representative: { username: "", full_name: "" },
          dues_reason: "+cmd|' /C calc'!A0",
        }),
        sponsorRow(2, { representative: { username: "@SUM(A1)", full_name: "" } }),
        sponsorRow(3, { representative: { username: "bob", full_name: "@SUM(A1)" } }),
      ]);
      const writeText = stubClipboard();
      const wrapper = mount(MembershipSponsorsPage, { props: { bootstrap } });
      await flushPromises();
      await flushPromises();

      await wrapper.get("[data-export-copy]").trigger("click");
      await flushPromises();
      await flushPromises();

      const lines = String(writeText.mock.calls[0]?.[0]).split("\n");
      expect(lines[1]).toBe('"\'=1+1","","Gold Sponsor","20000","\'+cmd|\' /C calc\'!A0","2026-04-28 (5 days left)"');
      expect(lines[2]).toContain('"\'@SUM(A1)"');
      expect(lines[3]).toContain('"\'@SUM(A1) (bob)"');
    });

    it("says to copy by hand when the browser refuses the clipboard", async () => {
      stubSponsorsApi([sponsorRow(1)]);
      stubClipboard().mockRejectedValue(new Error("denied"));
      Object.defineProperty(document, "execCommand", { configurable: true, value: () => false });
      const wrapper = mount(MembershipSponsorsPage, { props: { bootstrap } });
      await flushPromises();

      await wrapper.get("[data-export-copy]").trigger("click");
      await flushPromises();

      expect(wrapper.get('[role="alert"]').text()).toBe("Could not copy to the clipboard. Select the text and copy it manually.");
    });

    it("turns the page and keeps it in the address", async () => {
      stubSponsorsApi(Array.from({ length: 30 }, (_, index) => sponsorRow(index + 1)));
      const wrapper = mount(MembershipSponsorsPage, { props: { bootstrap } });
      await flushPromises();

      await wrapper.get('a.page-link[aria-label="Next"]').trigger("click");
      await flushPromises();

      expect(wrapper.findAll("tbody tr")).toHaveLength(5);
      expect(window.location.search).toBe("?page=2");
    });

    it("says so when the full list cannot be loaded", async () => {
      vi.stubGlobal("fetch", vi.fn()
        .mockResolvedValueOnce(new Response(JSON.stringify({ data: [sponsorRow(1)], pagination: { count: 30, page: 1, num_pages: 2, page_size: 25 } })))
        .mockResolvedValueOnce(new Response("<html>Server Error</html>", { status: 500 })));
      const writeText = stubClipboard();
      const wrapper = mount(MembershipSponsorsPage, { props: { bootstrap } });
      await flushPromises();

      await wrapper.get("[data-export-copy]").trigger("click");
      await flushPromises();

      expect(writeText).not.toHaveBeenCalled();
      expect(wrapper.get('[role="alert"]').text()).toContain("Could not load all sponsors");
    });
  });
});
