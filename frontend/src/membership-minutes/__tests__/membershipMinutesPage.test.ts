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
    "?start=2026-2-3&end=2026-11-18",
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

  it("labels the date range controls", () => {
    vi.stubGlobal("fetch", vi.fn());
    const wrapper = mount(MembershipMinutesPage, { props: { bootstrap } });

    expect(wrapper.get("label[for='minutes-start']").text()).toBe("Start date");
    expect(wrapper.get("label[for='minutes-end']").text()).toBe("End date");
  });
});
