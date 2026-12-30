import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import ElectionStartAutomation from "../ElectionStartAutomation.vue";
import type { ElectionStartAutomationBootstrap, ElectionStartPreview, ElectionMailProgress } from "../types";

const bootstrap: ElectionStartAutomationBootstrap = {
  startApiUrl: "/api/v1/elections/1/start",
  startPreviewApiUrl: "/api/v1/elections/1/start-preview",
  startProgressApiUrl: "/api/v1/elections/1/mail-progress?kind=start",
  autoStartApiUrl: "/api/v1/elections/1/auto-start",
};

function preview(overrides: Partial<ElectionStartPreview> = {}): ElectionStartPreview {
  return {
    election_name: "Board election",
    start_datetime: "2026-01-05T10:00:00+00:00",
    end_datetime: "2999-01-12T10:00:00+00:00",
    quorum: 40,
    number_of_seats: 1,
    candidate_count: 2,
    eligible_voter_count: 260,
    fillable_seat_count: 1,
    ...overrides,
  };
}

function progress(overrides: Partial<ElectionMailProgress> = {}): ElectionMailProgress {
  return {
    state: "running",
    total: 200,
    processed: 50,
    emailed: 50,
    skipped: 0,
    failures: 0,
    delivered: 0,
    pending_delivery: 0,
    delivery_failed: 0,
    message: "",
    updated_at: 0,
    ...overrides,
  };
}

function jsonResponse(body: object, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

/** Answer the preview GET, then every other call with `startBody`. */
function stubFetch(startBody: object, startStatus = 200, previewBody: object = { ok: true, start_preview: preview() }) {
  const fetchMock = vi.fn(async (url: string) => {
    if (url === bootstrap.startPreviewApiUrl) {
      return jsonResponse(previewBody);
    }
    return jsonResponse(startBody, startStatus);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

async function confirmStart(wrapper: VueWrapper): Promise<void> {
  await wrapper.get("button.btn-success").trigger("click");
  await flushPromises();
  await wrapper.get("#start-election-submit").trigger("click");
  await flushPromises();
}

describe("ElectionStartAutomation", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("lists what the start fixes, from the server, and says it opens now rather than as planned", async () => {
    stubFetch({ ok: true, mail_progress: progress() }, 200, {
      ok: true,
      start_preview: preview({ start_datetime: "2998-12-31T10:00:00+00:00", number_of_seats: 2, candidate_count: 4, eligible_voter_count: 17 }),
    });

    const wrapper = mount(ElectionStartAutomation, { props: { bootstrap, startDatetime: null, autoStartEnabled: false } });
    await wrapper.get("button.btn-success").trigger("click");
    await flushPromises();

    const modal = wrapper.get("#start-election-modal");
    const facts = modal.findAll("dt").map((term, index) => [term.text(), modal.findAll("dd")[index].text()]);
    expect(facts).toEqual([
      ["Election", "Board election"],
      ["Opens", "Now, not on Dec 31, 2998, 10:00 UTC"],
      ["Ends", "Jan 12, 2999, 10:00 UTC"],
      ["Seats", "2"],
      ["Quorum", "40%"],
      ["Candidates", "4"],
      ["Voters", "17"],
    ]);
    expect(modal.text()).toContain("Seats, quorum, candidates and exclusion groups can't be changed after this.");
    expect(modal.text()).not.toContain("Your changes were saved.");
    expect(wrapper.get("#start-election-submit").text()).toBe("Start and email 17 voters");
  });

  it("says only Now once the planned start has passed", async () => {
    stubFetch({ ok: true }, 200, { ok: true, start_preview: preview({ eligible_voter_count: 1 }) });

    const wrapper = mount(ElectionStartAutomation, { props: { bootstrap, startDatetime: null, autoStartEnabled: false } });
    await wrapper.get("button.btn-success").trigger("click");
    await flushPromises();

    expect(wrapper.findAll("#start-election-modal dd")[1].text()).toBe("Now");
    expect(wrapper.get("#start-election-submit").text()).toBe("Start and email 1 voter");
  });

  it("confirms the start with the electorate size and the vacant seat warning", async () => {
    stubFetch({ ok: true, mail_progress: progress() }, 200, {
      ok: true,
      start_preview: preview({ number_of_seats: 3, candidate_count: 1 }),
    });

    const wrapper = mount(ElectionStartAutomation, { props: { bootstrap, startDatetime: null, autoStartEnabled: false } });
    await wrapper.get("button.btn-success").trigger("click");
    await flushPromises();

    expect(wrapper.get("#start-election-modal").text()).toContain("so it will finish with 2 vacant seats");
    expect(wrapper.get(".js-eligible-voters-count").text()).toBe("260");
  });

  it("warns, without blocking the start, when the exclusion group limits leave seats unfillable", async () => {
    stubFetch({ ok: true, mail_progress: progress() }, 200, {
      ok: true,
      start_preview: preview({ number_of_seats: 3, candidate_count: 4, fillable_seat_count: 2 }),
    });

    const wrapper = mount(ElectionStartAutomation, { props: { bootstrap, startDatetime: null, autoStartEnabled: false } });
    await wrapper.get("button.btn-success").trigger("click");
    await flushPromises();

    const text = wrapper.get("#start-election-modal").text();
    expect(text).toContain("The exclusion group limits allow at most 2 winners, so this election will finish with 1 vacant seat");
    expect(wrapper.get("#start-election-submit").attributes("disabled")).toBeUndefined();
  });

  it("names both causes when the candidates and the exclusion group limits each cost a seat", async () => {
    stubFetch({ ok: true, mail_progress: progress() }, 200, {
      ok: true,
      start_preview: preview({ number_of_seats: 4, candidate_count: 3, fillable_seat_count: 2 }),
    });

    const wrapper = mount(ElectionStartAutomation, { props: { bootstrap, startDatetime: null, autoStartEnabled: false } });
    await wrapper.get("button.btn-success").trigger("click");
    await flushPromises();

    expect(wrapper.get("#start-election-modal").text()).toContain(
      "This election has 4 seats but only 3 candidates, and the exclusion group limits allow at most 2 winners, so it will finish with 2 vacant seats.",
    );
  });

  it("omits the vacant seat warning when every seat has a candidate", async () => {
    stubFetch({ ok: true, mail_progress: progress() });

    const wrapper = mount(ElectionStartAutomation, { props: { bootstrap, startDatetime: null, autoStartEnabled: false } });
    await wrapper.get("button.btn-success").trigger("click");
    await flushPromises();

    expect(wrapper.get("#start-election-modal").text()).not.toContain("vacant seat");
  });

  it("does nothing until the start is confirmed", async () => {
    const fetchMock = stubFetch({ ok: true, mail_progress: progress() });

    const wrapper = mount(ElectionStartAutomation, { props: { bootstrap, startDatetime: null, autoStartEnabled: false } });
    await wrapper.get("button.btn-success").trigger("click");
    await flushPromises();

    expect(fetchMock.mock.calls.filter((call) => call[0] === bootstrap.startApiUrl)).toHaveLength(0);

    await wrapper.get(".modal-footer button.btn-outline-secondary").trigger("click");
    expect(wrapper.find("#start-election-modal").exists()).toBe(false);
  });

  it("shows a progress modal with the share of credential emails queued", async () => {
    stubFetch({ ok: true, mail_progress: progress() });

    const wrapper = mount(ElectionStartAutomation, { props: { bootstrap, startDatetime: null, autoStartEnabled: false } });
    await confirmStart(wrapper);

    expect(wrapper.find("#start-election-modal").exists()).toBe(false);
    expect(wrapper.get(".progress-bar").attributes("style")).toContain("width: 25%");
    expect(wrapper.get("[data-mail-progress-counts]").text()).toContain("50 of 200 credential emails queued");
  });

  it("ignores repeated clicks while a start is under way", async () => {
    const fetchMock = stubFetch({ ok: true, mail_progress: progress() });

    const wrapper = mount(ElectionStartAutomation, { props: { bootstrap, startDatetime: null, autoStartEnabled: false } });
    await confirmStart(wrapper);

    const startButton = wrapper.get("button.btn-success");
    await startButton.trigger("click");
    await startButton.trigger("click");
    await flushPromises();

    expect(startButton.attributes("disabled")).toBeDefined();
    expect(fetchMock.mock.calls.filter((call) => call[0] === bootstrap.startApiUrl)).toHaveLength(1);
  });

  it("reports a finished delivery and offers to continue", async () => {
    stubFetch({ ok: true, mail_progress: progress({ state: "done", processed: 200, emailed: 198, skipped: 2 }) });

    const wrapper = mount(ElectionStartAutomation, { props: { bootstrap, startDatetime: null, autoStartEnabled: false } });
    await confirmStart(wrapper);

    expect(wrapper.get(".modal-title").text()).toBe("Election started");
    expect(wrapper.get(".progress-bar").classes()).toContain("bg-success");
    expect(wrapper.get("[data-mail-progress-counts]").text()).toContain("2 skipped");
    expect(wrapper.get("[data-mail-progress-continue]").attributes("disabled")).toBeUndefined();
    expect(wrapper.emitted("started")).toBeUndefined();

    await wrapper.get("[data-mail-progress-continue]").trigger("click");
    expect(wrapper.emitted("started")).toHaveLength(1);
  });

  it("reports the start at once when there is no delivery to follow", async () => {
    stubFetch({ ok: true, mail_progress: null });

    const wrapper = mount(ElectionStartAutomation, { props: { bootstrap, startDatetime: null, autoStartEnabled: false } });
    await confirmStart(wrapper);

    expect(wrapper.emitted("started")).toHaveLength(1);
  });

  it("lists every reason the server rejected the start", async () => {
    stubFetch({ ok: false, errors: { __all__: ["Candidate is not eligible: alice", "No eligible voters were found for this election."] } }, 400);

    const wrapper = mount(ElectionStartAutomation, { props: { bootstrap, startDatetime: null, autoStartEnabled: false } });
    await confirmStart(wrapper);

    const modal = wrapper.get("#start-election-modal");
    expect(modal.get(".alert-danger").text()).toContain("Candidate is not eligible: alice");
    expect(modal.get(".alert-danger").text()).toContain("No eligible voters were found for this election.");
    expect(wrapper.get("#start-election-submit").attributes("disabled")).toBeUndefined();
  });

  it("warns when delivery stopped before finishing", async () => {
    stubFetch({ ok: true, mail_progress: progress({ state: "stalled", message: "Credential delivery stopped before it finished." }) });

    const wrapper = mount(ElectionStartAutomation, { props: { bootstrap, startDatetime: null, autoStartEnabled: false } });
    await confirmStart(wrapper);

    expect(wrapper.get(".progress-bar").classes()).toContain("bg-danger");
    expect(wrapper.get(".alert-warning").text()).toBe("Credential delivery stopped before it finished.");
  });

  it.each([
    ["refuses, saying why", { ok: false, error: "The end date must be in the future." }, 400, "The end date must be in the future."],
    ["has no preview", { ok: false }, 200, "Unable to prepare the election start."],
  ])("offers no start when the server %s", async (_case, body, status, shown) => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(body, status)));
    const wrapper = mount(ElectionStartAutomation, { props: { bootstrap, startDatetime: null, autoStartEnabled: false } });

    await wrapper.get("button.btn-success").trigger("click");
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe(shown);
    expect(wrapper.find("#start-election-modal").exists()).toBe(false);
    expect(wrapper.get("button.btn-success").attributes("disabled")).toBeUndefined();
  });

  it("says so when the automatic start cannot be changed, and keeps the setting", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse({ ok: false, error: "Only draft elections can be changed." }, 400)));
    const wrapper = mount(ElectionStartAutomation, { props: { bootstrap, startDatetime: null, autoStartEnabled: true } });

    await wrapper.get('[aria-label="Cancel automatic start"]').trigger("click");
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("Only draft elections can be changed.");
    expect(wrapper.emitted("update:autoStartEnabled")).toBeUndefined();
    expect(wrapper.get('[aria-label="Cancel automatic start"]').attributes("disabled")).toBeUndefined();
  });

  it("cannot be cancelled while the start is being sent", async () => {
    vi.stubGlobal("fetch", vi.fn((url: string) => (url === bootstrap.startPreviewApiUrl
      ? Promise.resolve(jsonResponse({ ok: true, start_preview: preview() }))
      : new Promise<Response>(() => {}))));
    const wrapper = mount(ElectionStartAutomation, { props: { bootstrap, startDatetime: null, autoStartEnabled: false }, attachTo: document.body });
    await confirmStart(wrapper);

    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    await flushPromises();

    expect(wrapper.find("#start-election-modal").exists()).toBe(true);
    expect(wrapper.get(".modal-footer button.btn-outline-secondary").attributes("disabled")).toBeDefined();
    wrapper.unmount();
  });

  it("reports the start once the server no longer tracks the delivery", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === bootstrap.startPreviewApiUrl) {
        return jsonResponse({ ok: true, start_preview: preview() });
      }
      return jsonResponse({ ok: true, mail_progress: url === bootstrap.startApiUrl ? progress() : null });
    }));
    const wrapper = mount(ElectionStartAutomation, { props: { bootstrap, startDatetime: null, autoStartEnabled: false } });
    await confirmStart(wrapper);
    expect(wrapper.emitted("started")).toBeUndefined();

    await vi.advanceTimersByTimeAsync(1000);

    expect(wrapper.emitted("started")).toHaveLength(1);
    vi.useRealTimers();
  });

  it("shows the automatic start flag it is given and reports the server's answer to a toggle", async () => {
    stubFetch({ ok: true, election: { id: 1, status: "draft", auto_start_enabled: false, auto_end_enabled: false } });

    const wrapper = mount(ElectionStartAutomation, { props: { bootstrap, startDatetime: null, autoStartEnabled: true } });
    const toggle = wrapper.get('[aria-label="Cancel automatic start"]');
    expect(toggle.attributes("aria-pressed")).toBe("true");

    await toggle.trigger("click");
    await flushPromises();

    expect(wrapper.emitted("update:autoStartEnabled")).toEqual([[false]]);
  });

  const LOCKS = "Starting an election sends credential emails to all eligible voters and locks settings.";

  it.each([
    ["off with a start ahead", false, "2999-12-31T10:00:00+00:00", `${LOCKS} The triangle starts it on its own on Dec 31, 2999, 10:00 UTC.`],
    ["off without a start", false, null, LOCKS],
    ["off with a start passed", false, "2020-12-31T10:00:00+00:00", LOCKS],
    [
      "on",
      true,
      "2999-12-31T10:00:00+00:00",
      "Scheduled. Starts on its own on Dec 31, 2999, 10:00 UTC and emails every eligible voter their credential. Pause cancels the schedule.",
    ],
    ["on with a start passed", true, "2020-12-31T10:00:00+00:00", "Scheduled. Pause cancels the schedule."],
  ])("says below the buttons what they do: %s", (_state, autoStartEnabled, startDatetime, words) => {
    const wrapper = mount(ElectionStartAutomation, { props: { bootstrap, startDatetime, autoStartEnabled } });

    expect(wrapper.get("[data-election-automation-note]").text().replace(/\s+/g, " ")).toBe(words);
  });
});
