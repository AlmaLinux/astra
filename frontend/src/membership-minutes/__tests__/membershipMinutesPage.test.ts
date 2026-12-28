import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import MembershipMinutesPage from "../MembershipMinutesPage.vue";

const bootstrap = { apiUrl: "/api/v1/membership/minutes", requestUrlTemplate: "/membership/request/__request_id__/" };

function minutesResponse(start: string, end: string): Response {
  return new Response(JSON.stringify({
    start,
    end,
    summary: { received_or_updated: 0, earlier_pending: 0, rfi: 0, declined: 0, accepted: 0, pending: 0 },
    categories: [],
  }));
}

describe("MembershipMinutesPage", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    window.history.replaceState(null, "", "/");
  });

  it("generates the minutes for a shared link's range and keeps other query parameters", async () => {
    window.history.replaceState(null, "", "/membership/minutes/?start=2026-10-25&end=2026-11-18&foo=bar");
    const fetchMock = vi.fn(async (_url: string) => minutesResponse("2026-10-25", "2026-11-18"));
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipMinutesPage, { props: { bootstrap } });
    await flushPromises();

    expect(String(fetchMock.mock.calls[0]?.[0])).toBe("/api/v1/membership/minutes?start=2026-10-25&end=2026-11-18");
    expect(wrapper.text()).toContain("Summary of requests between Oct 25, 2026 and Nov 18, 2026:");
    const params = new URLSearchParams(window.location.search);
    expect([params.get("start"), params.get("end"), params.get("foo")]).toEqual(["2026-10-25", "2026-11-18", "bar"]);
  });

  it.each([
    "?start=2026-10-25",
    "?start=2026-13-01&end=2026-11-18",
    "?start=2026-11-19&end=2026-11-18",
  ])("ignores the invalid range %s and waits for the user", async (search) => {
    window.history.replaceState(null, "", `/membership/minutes/${search}`);
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipMinutesPage, { props: { bootstrap } });
    await flushPromises();

    expect(fetchMock).not.toHaveBeenCalled();
    const today = new Date().toISOString().slice(0, 10);
    expect(wrapper.get<HTMLInputElement>("#minutes-end").element.value).toBe(today);
  });

  async function generated() {
    vi.stubGlobal("fetch", vi.fn(async () => minutesResponse("2026-10-25", "2026-11-18")));
    const wrapper = mount(MembershipMinutesPage, { props: { bootstrap } });
    await wrapper.get("#minutes-start").setValue("2026-10-25");
    await wrapper.get("#minutes-end").setValue("2026-11-18");
    await wrapper.get("button.btn-primary").trigger("click");
    await flushPromises();
    return wrapper;
  }

  const copyButton = (wrapper: Awaited<ReturnType<typeof generated>>) => wrapper.get(".card-header button");

  it("generates the range picked and copies it as rich and plain text", async () => {
    class FakeClipboardItem {
      constructor(readonly items: Record<string, Blob>) {}
    }
    const write = vi.fn(async (_items: FakeClipboardItem[]) => {});
    vi.stubGlobal("ClipboardItem", FakeClipboardItem);
    vi.stubGlobal("navigator", { clipboard: { write } });
    const wrapper = await generated();
    expect(fetch).toHaveBeenCalledWith("/api/v1/membership/minutes?start=2026-10-25&end=2026-11-18", expect.anything());

    await copyButton(wrapper).trigger("click");
    await flushPromises();

    const items = write.mock.calls[0]![0][0]!.items;
    expect(await items["text/html"]!.text()).toContain("<li>Summary of requests between Oct 25, 2026");
    expect(items["text/plain"]).toBeDefined();
    expect(copyButton(wrapper).text()).toBe("Copied!");
  });

  it("copies plain text where the browser cannot copy rich text", async () => {
    const writeText = vi.fn(async (_text: string) => {});
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    const wrapper = await generated();

    await copyButton(wrapper).trigger("click");
    await flushPromises();

    expect(writeText).toHaveBeenCalledTimes(1);
    expect(copyButton(wrapper).text()).toBe("Copied!");
  });

  it.each([
    ["refuses", { writeText: async () => { throw new DOMException("denied", "NotAllowedError"); } }, true],
    ["is missing", undefined, false],
  ])("does not claim a copy when the clipboard %s", async (_name, clipboard, explains) => {
    vi.stubGlobal("navigator", { clipboard });
    const wrapper = await generated();

    await copyButton(wrapper).trigger("click");
    await flushPromises();

    expect(copyButton(wrapper).text()).toBe("Copy to clipboard");
    expect(wrapper.text().includes("Could not copy to the clipboard.")).toBe(explains);
  });

  it("says why the minutes could not be generated", async () => {
    window.history.replaceState(null, "", "/membership/minutes/?start=2026-10-25&end=2026-11-18");
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ error: "Date range too large." }), { status: 400 })));

    const wrapper = mount(MembershipMinutesPage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.get('[role="alert"]').text()).toBe("Date range too large.");
    expect(wrapper.text()).not.toContain("Generated minutes");
  });

  it("labels the date range controls", () => {
    vi.stubGlobal("fetch", vi.fn());
    const wrapper = mount(MembershipMinutesPage, { props: { bootstrap } });

    expect(wrapper.get("label[for='minutes-start']").text()).toBe("Start date");
    expect(wrapper.get("label[for='minutes-end']").text()).toBe("End date");
  });
});
