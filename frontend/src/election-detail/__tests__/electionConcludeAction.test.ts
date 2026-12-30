import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import ElectionConcludeAction from "../ElectionConcludeAction.vue";
import type { ElectionTurnoutStats } from "../types";

const quorumNotMet: ElectionTurnoutStats = {
  participating_voter_count: 1,
  participating_vote_weight_total: 1,
  eligible_voter_count: 30,
  eligible_vote_weight_total: 30,
  required_participating_voter_count: 3,
  required_participating_vote_weight_total: 3,
  quorum_met: false,
  quorum_percent: 10,
  quorum_required: true,
  participating_voter_percent: 3,
  participating_vote_weight_percent: 3,
};

const props = {
  electionName: "Board election",
  turnoutStats: quorumNotMet,
  autoEndEnabled: false,
  votersUnreached: 0,
  endDatetime: null as string | null,
  concludeApiUrl: "/api/v1/elections/1/conclude",
  autoEndApiUrl: "/api/v1/elections/1/auto-end",
};

const quorumMetProps = { ...props, turnoutStats: { ...quorumNotMet, quorum_met: true } };

describe("ElectionConcludeAction", () => {
  afterEach(() => {
    document.cookie = "";
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it.each([
    [2, "2 voters haven't received their credentials."],
    [1, "1 voter hasn't received their credentials."],
  ])("warns, without blocking, when %i voters are unreached", async (count, message) => {
    const wrapper = mount(ElectionConcludeAction, { props: { ...quorumMetProps, votersUnreached: count } });

    await wrapper.get("button.btn-danger").trigger("click");
    await wrapper.get("#conclude-confirm").setValue("Board election");

    expect(wrapper.get("[data-voters-unreached]").text().replace(/\s+/g, " ")).toContain(message);
    expect(wrapper.get("#conclude-submit").attributes("disabled")).toBeUndefined();
  });

  it("says that concluding emails nobody", async () => {
    const wrapper = mount(ElectionConcludeAction, { props: quorumMetProps });

    await wrapper.get("button.btn-danger").trigger("click");

    expect(wrapper.get(".modal-body").text()).toContain("No email goes out; the winners are announced separately.");
  });

  it("shows no delivery warning when every voter was reached", async () => {
    const wrapper = mount(ElectionConcludeAction, { props: quorumMetProps });

    await wrapper.get("button.btn-danger").trigger("click");

    expect(wrapper.find("[data-voters-unreached]").exists()).toBe(false);
  });

  it("blocks concluding below quorum until it is confirmed, and sends the confirmation", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ ok: true, tally_error: null, election: { id: 1, status: "tallied" } }), { status: 200 })),
    );
    const wrapper = mount(ElectionConcludeAction, { props });

    await wrapper.get("button.btn-danger").trigger("click");
    await wrapper.get("#conclude-confirm").setValue("Board election");
    expect(wrapper.get("#conclude-submit").attributes("disabled")).toBeDefined();
    expect(wrapper.get("#conclude-submit").element.parentElement?.getAttribute("title")).toBe(
      "Confirm that you want to conclude without quorum first.",
    );

    await wrapper.get("#conclude-confirm-without-quorum").setValue(true);
    expect(wrapper.get("#conclude-submit").attributes("disabled")).toBeUndefined();
    await wrapper.get("form").trigger("submit.prevent");
    await flushPromises();

    const body = JSON.parse(String(vi.mocked(fetch).mock.calls[0][1]?.body));
    expect(body.confirm_without_quorum).toBe(true);
  });

  it("asks for the quorum confirmation again after the dialog is cancelled", async () => {
    const wrapper = mount(ElectionConcludeAction, { props });
    await wrapper.get("button.btn-danger").trigger("click");
    await wrapper.get("#conclude-confirm-without-quorum").setValue(true);

    await wrapper.get(".modal-footer button.btn-outline-secondary").trigger("click");
    await wrapper.get("button.btn-danger").trigger("click");

    expect(wrapper.get<HTMLInputElement>("#conclude-confirm-without-quorum").element.checked).toBe(false);
  });

  it.each([
    ["met", { ...quorumNotMet, quorum_met: true }],
    ["not required", { ...quorumNotMet, quorum_required: false }],
    ["unknown", null],
  ])("does not warn when quorum is %s", async (_label, turnoutStats) => {
    const wrapper = mount(ElectionConcludeAction, { props: { ...props, turnoutStats } });

    await wrapper.get("button.btn-danger").trigger("click");

    expect(wrapper.text()).not.toContain("Quorum not met");
    expect(wrapper.find("#conclude-confirm-without-quorum").exists()).toBe(false);
  });

  it("tells the manager why the tally failed after the election was closed", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(
        JSON.stringify({ ok: true, tally_error: "tally exploded", election: { id: 1, status: "closed" } }),
        { status: 200 },
      )),
    );
    const wrapper = mount(ElectionConcludeAction, { props: quorumMetProps });

    await wrapper.get("button.btn-danger").trigger("click");
    await wrapper.get("#conclude-confirm").setValue("Board election");
    await wrapper.get("form").trigger("submit.prevent");
    await flushPromises();

    expect(wrapper.text()).toContain("The election was closed, but the tally failed: tally exploded");
    // Reporting the conclusion now would replace this card before the manager has read why.
    expect(wrapper.emitted("concluded")).toBeUndefined();

    await wrapper.get("[data-election-conclude-continue]").trigger("click");
    expect(wrapper.emitted("concluded")).toHaveLength(1);
  });

  it("reports the conclusion once the election is closed and tallied", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(
        JSON.stringify({ ok: true, tally_error: null, election: { id: 1, status: "tallied" } }),
        { status: 200 },
      )),
    );

    const wrapper = mount(ElectionConcludeAction, { props: quorumMetProps });

    await wrapper.get("button.btn-danger").trigger("click");
    await wrapper.get("#conclude-confirm").setValue("Board election");
    await wrapper.get("form").trigger("submit.prevent");
    await flushPromises();

    expect(wrapper.emitted("concluded")).toHaveLength(1);
  });

  it("closes without tallying when told to", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ ok: true, tally_error: null, election: { id: 1, status: "closed" } })));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(ElectionConcludeAction, { props: quorumMetProps });

    await wrapper.get("button.btn-danger").trigger("click");
    await wrapper.get("#conclude-confirm").setValue("Board election");
    await wrapper.get("#conclude-skip-tally").setValue(true);
    await wrapper.get("form").trigger("submit.prevent");
    await flushPromises();

    expect(JSON.parse(String(vi.mocked(fetch).mock.calls[0]![1]?.body)).skip_tally).toBe(true);
  });

  // Pressing Enter submits the form whatever the button says.
  it("sends nothing for a wrong name or when cancelled, and only once for a repeated submit", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ ok: true, tally_error: null })));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(ElectionConcludeAction, { props: quorumMetProps });

    await wrapper.get("button.btn-danger").trigger("click");
    await wrapper.get("#conclude-confirm").setValue("Board");
    await wrapper.get("form").trigger("submit.prevent");
    await wrapper.get(".modal-footer button.btn-outline-secondary").trigger("click");
    expect(wrapper.find("#conclude-election-modal").exists()).toBe(false);
    expect(fetchMock).not.toHaveBeenCalled();

    await wrapper.get("button.btn-danger").trigger("click");
    await wrapper.get("#conclude-confirm").setValue("Board election");
    await wrapper.get("form").trigger("submit.prevent");
    await wrapper.get("form").trigger("submit.prevent");
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("says so when the automatic end cannot be changed", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ok: false, error: "Only open elections can be changed." }), { status: 400 })));
    const wrapper = mount(ElectionConcludeAction, { props });

    await wrapper.get('[aria-label="Enable automatic end at the scheduled end time"]').trigger("click");
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("Only open elections can be changed.");
    expect(wrapper.emitted("update:autoEndEnabled")).toBeUndefined();
  });

  it("reports the automatic end flag the server answers with", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(
        JSON.stringify({ ok: true, election: { id: 1, status: "open", auto_start_enabled: false, auto_end_enabled: true } }),
        { status: 200 },
      )),
    );

    const wrapper = mount(ElectionConcludeAction, { props });

    await wrapper.get('[aria-label="Enable automatic end at the scheduled end time"]').trigger("click");
    await flushPromises();

    expect(wrapper.emitted("update:autoEndEnabled")).toEqual([[true]]);
  });

  it.each([
    [
      "off with an end ahead",
      false,
      "2999-01-07T10:00:00+00:00",
      "The triangle closes it on its own on Jan 7, 2999, 10:00 UTC if quorum is met. It doesn't count the votes.",
    ],
    [
      "on",
      true,
      "2999-01-07T10:00:00+00:00",
      "Scheduled. Closes on its own on Jan 7, 2999, 10:00 UTC if quorum is met, without counting the votes. Pause cancels the schedule.",
    ],
    [
      "on with the end passed",
      true,
      "2020-01-07T10:00:00+00:00",
      "Scheduled. Closes on its own once quorum is met, without counting the votes. Pause cancels the schedule.",
    ],
  ])("says below the buttons what the triangle and pause do: %s", (_state, autoEndEnabled, endDatetime, words) => {
    const wrapper = mount(ElectionConcludeAction, { props: { ...props, autoEndEnabled, endDatetime } });

    expect(wrapper.get("[data-election-automation-note]").text().replace(/\s+/g, " ")).toBe(words);
  });

  it("says nothing about the triangle once the end has passed", () => {
    const wrapper = mount(ElectionConcludeAction, { props: { ...props, endDatetime: "2020-01-07T10:00:00+00:00" } });

    expect(wrapper.find("[data-election-automation-note]").exists()).toBe(false);
  });
});
