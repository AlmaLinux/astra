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
  undeliveredCredentialEmails: 0,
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

  it("opens the modal, warns from the API's quorum data, and requires matching confirmation", async () => {
    const wrapper = mount(ElectionConcludeAction, { props });

    await wrapper.get("button.btn-danger").trigger("click");

    expect(wrapper.text()).toContain(
      "Quorum not met: 1 of 3 required voters have participated. Concluding now will mark this election as concluded without meeting quorum.",
    );
    expect(wrapper.get("#conclude-submit").attributes("disabled")).toBeDefined();
    expect(wrapper.get("#conclude-submit").element.parentElement?.getAttribute("title")).toBe("Type the election name to confirm first.");

    await wrapper.get("#conclude-confirm").setValue("Board election");
    // The typed name is not enough below quorum: the shortfall has its own checkbox.
    expect(wrapper.get("#conclude-submit").attributes("disabled")).toBeDefined();
    await wrapper.get("#conclude-confirm-without-quorum").setValue(true);
    expect(wrapper.get("#conclude-submit").attributes("disabled")).toBeUndefined();
  });

  it.each([
    [2, "2 voting credential emails have not been delivered yet. Concluding deletes them"],
    [1, "1 voting credential email has not been delivered yet. Concluding deletes it"],
  ])("warns, without blocking, when %i credential emails are still undelivered", async (count, message) => {
    const wrapper = mount(ElectionConcludeAction, { props: { ...quorumMetProps, undeliveredCredentialEmails: count } });

    await wrapper.get("button.btn-danger").trigger("click");
    await wrapper.get("#conclude-confirm").setValue("Board election");

    expect(wrapper.get("[data-undelivered-credentials]").text().replace(/\s+/g, " ")).toContain(message);
    expect(wrapper.get("#conclude-submit").attributes("disabled")).toBeUndefined();
  });

  it("shows no delivery warning when every credential email went out", async () => {
    const wrapper = mount(ElectionConcludeAction, { props: quorumMetProps });

    await wrapper.get("button.btn-danger").trigger("click");

    expect(wrapper.find("[data-undelivered-credentials]").exists()).toBe(false);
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

  it("matches the legacy conclude modal body spacing", async () => {
    const wrapper = mount(ElectionConcludeAction, { props });

    await wrapper.get("button.btn-danger").trigger("click");

    expect(wrapper.get("#conclude-skip-tally").element.closest(".form-check")?.className).toBe("form-check");
  });

  it("renders API errors when the conclude request fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ ok: false, error: "Only open elections can be concluded." }), { status: 400 })),
    );

    const wrapper = mount(ElectionConcludeAction, { props: quorumMetProps });

    await wrapper.get("button.btn-danger").trigger("click");
    await wrapper.get("#conclude-confirm").setValue("Board election");
    await wrapper.get("form").trigger("submit.prevent");
    await flushPromises();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(wrapper.text()).toContain("Only open elections can be concluded.");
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
});
