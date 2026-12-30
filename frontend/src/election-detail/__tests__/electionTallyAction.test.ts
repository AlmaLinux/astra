import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import ElectionTallyAction from "../ElectionTallyAction.vue";
import ElectionTurnoutSummary from "../ElectionTurnoutSummary.vue";

const props = {
  apiUrl: "/api/v1/elections/1/tally",
  electionName: "Board election",
  turnoutStats: null,
};

const quorumNotMet = {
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

describe("ElectionTallyAction", () => {
  afterEach(() => {
    document.cookie = "";
    vi.restoreAllMocks();
  });

  it("counts one voter in the singular in the quorum line", () => {
    const wrapper = mount(ElectionTurnoutSummary, { props: { stats: { ...quorumNotMet, required_participating_voter_count: 1 } } });

    expect(wrapper.text()).toMatch(/Quorum:\s*1 voter and/);
  });

  it("says that counting emails nobody", async () => {
    const wrapper = mount(ElectionTallyAction, { props });

    await wrapper.get("button.btn-primary").trigger("click");

    expect(wrapper.get(".modal-body").text()).toContain("No email goes out; the winners are announced separately.");
  });

  it("submits to the tally endpoint and reports the tally", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ ok: true, election: { id: 1, status: "tallied" } }), { status: 200 })),
    );

    const wrapper = mount(ElectionTallyAction, {
      props,
    });

    await wrapper.get("button.btn-primary").trigger("click");
    await wrapper.get("#tally-confirm").setValue("Board election");
    await wrapper.get("form").trigger("submit.prevent");
    await flushPromises();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch).toHaveBeenCalledWith(
      "/api/v1/elections/1/tally",
      expect.objectContaining({ method: "POST" }),
    );
    expect(wrapper.emitted("tallied")).toHaveLength(1);
    expect(wrapper.find("#tally-election-modal").exists()).toBe(false);
  });

  it("blocks tallying below quorum until it is confirmed, and sends the confirmation", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ ok: true, election: { id: 1, status: "tallied" } }), { status: 200 })),
    );
    const wrapper = mount(ElectionTallyAction, { props: { ...props, turnoutStats: quorumNotMet } });

    await wrapper.get("button.btn-primary").trigger("click");
    expect(wrapper.text()).toContain("Quorum not met: 1 of 3 required voters have participated.");
    // A count of one is not "1 voters".
    await wrapper.setProps({ turnoutStats: { ...quorumNotMet, participating_voter_count: 0, required_participating_voter_count: 1 } });
    expect(wrapper.text()).toContain("Quorum not met: 0 of 1 required voter has participated.");
    await wrapper.get("#tally-confirm").setValue("Board election");
    expect(wrapper.get("#tally-submit").attributes("disabled")).toBeDefined();
    expect(wrapper.get("#tally-submit").element.parentElement?.getAttribute("title")).toBe(
      "Confirm that you want to tally without quorum first.",
    );

    await wrapper.get("#tally-confirm-without-quorum").setValue(true);
    await wrapper.get("form").trigger("submit.prevent");
    await flushPromises();

    expect(JSON.parse(String(vi.mocked(fetch).mock.calls[0][1]?.body)).confirm_without_quorum).toBe(true);
  });

  it("tallies nothing when the dialog is cancelled", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(ElectionTallyAction, { props });

    await wrapper.get("button.btn-primary").trigger("click");
    await wrapper.get(".modal-footer button.btn-outline-secondary").trigger("click");

    expect(wrapper.find("#tally-election-modal").exists()).toBe(false);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("renders generic errors when the tally request fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ ok: false, error: "Only closed elections can be tallied." }), { status: 400 })),
    );

    const wrapper = mount(ElectionTallyAction, {
      props,
    });

    await wrapper.get("button.btn-primary").trigger("click");
    await wrapper.get("#tally-confirm").setValue("Board election");
    await wrapper.get("form").trigger("submit.prevent");
    await flushPromises();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(wrapper.text()).toContain("Only closed elections can be tallied.");
  });
});
