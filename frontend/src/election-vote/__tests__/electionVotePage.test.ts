import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import ElectionVotePage from "../ElectionVotePage.vue";
import type { ElectionVoteBootstrap } from "../types";

const bootstrap: ElectionVoteBootstrap = {
  apiUrl: "/api/v1/elections/1/vote",
  submitApiUrl: "/api/v1/elections/1/vote/submit",
  verifyUrl: "/elections/ballot/verify/",
};

describe("ElectionVotePage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    document.cookie = "csrftoken=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
    window.location.hash = "";
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined });
  });

  it("loads the ballot, submits a ranking, and shows the receipt", async () => {
    document.cookie = "csrftoken=test-token; path=/";

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            election: {
              id: 1,
              name: "Board election",
              start_datetime: "2026-04-01T10:00:00+00:00",
              end_datetime: "2026-04-10T10:00:00+00:00",
              can_submit_vote: true,
              voter_votes: 2,
              algorithm_name: "Meek STV (PR Foundation reference rule, with exclusion groups)",
              algorithm_version: "2.0",
            },
            vote_weight_breakdown: [{ votes: 2, membership_type_name: "Individual", org_name: null }],
            candidates: [{ id: 11, username: "alice", full_name: "Alice User" }],
          }),
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            ok: true,
            election_id: 1,
            receipt_sent_to: "voter@example.com",
            ballot_hash: "receipt-123",
            nonce: "nonce-123",
            previous_chain_hash: "prev-123",
            chain_hash: "chain-123",
          }),
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(ElectionVotePage, {
      props: { bootstrap },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("Alice User (alice)");
    expect(wrapper.text()).toContain("Individual member");
    // The ranking list is named by its step's heading for assistive technology.
    const rankingList = wrapper.get("#election-ranking-list");
    expect(rankingList.attributes("role")).toBe("group");
    expect(wrapper.get(`#${rankingList.attributes("aria-labelledby")}`).text()).toBe("1. Rank the candidates");

    await wrapper.get('button.btn-outline-primary').trigger("click");
    await wrapper.get('#election-credential').setValue("cred-1");
    await wrapper.get('#election-vote-form').trigger("submit.prevent");

    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls[1][0]).toBe("/api/v1/elections/1/vote/submit");
    expect(wrapper.get("#election-receipt-box [role='status']").text()).toBe(
      "Your vote was recorded. We emailed a receipt to voter@example.com.",
    );
    expect(wrapper.get<HTMLTextAreaElement>('#election-receipt').element.value).toBe("receipt-123");
    expect(wrapper.get("#election-receipt-copy").attributes("title")).toBe("Copy ballot receipt code to clipboard");
    expect(wrapper.text()).toContain("With it you can check that your ballot is recorded.");
    // A fragment is not sent to the server, so the receipt stays out of access logs.
    expect(wrapper.get("#election-receipt-verify").attributes("href")).toBe("/elections/ballot/verify/#receipt=receipt-123");
    expect(wrapper.text()).toContain("Keep a copy: this page shows it only once.");
    // The rest of the values are there for checking the count, closed until asked for.
    const details = wrapper.get<HTMLDetailsElement>("#election-receipt-details");
    expect(details.element.open).toBe(false);
    expect(details.findAll("dt").map((term) => term.text())).toEqual(["Submission nonce", "Previous ledger hash", "Ledger hash"]);
    expect(details.findAll("dd").map((value) => value.text())).toEqual(["nonce-123", "prev-123", "chain-123"]);
    // Everything the later checks need, not just the nonce.
    expect(details.text()).toContain("Keep these values, your voting credential and the ranking you submitted.");
    expect(wrapper.text()).toContain("Meek STV (PR Foundation reference rule, with exclusion groups), version 2.0");
    expect(wrapper.find('a[href="/elections/algorithm/2.0/"]').exists()).toBe(true);
    expect(wrapper.text()).not.toContain("fixed-point");
  });

  it("keeps the ballot unsubmittable, saying what is missing, until it is complete", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({
      election: {
        id: 1,
        name: "Board election",
        start_datetime: "2026-04-01T10:00:00+00:00",
        end_datetime: "2026-04-10T10:00:00+00:00",
        can_submit_vote: true,
        voter_votes: 2,
      },
      vote_weight_breakdown: [],
      candidates: [{ id: 11, username: "alice", full_name: "Alice User" }],
    }))));
    const wrapper = mount(ElectionVotePage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    const submit = wrapper.get("#election-submit-button");
    // Text above the button, which a phone can read, in a region screen readers announce.
    const missing = () => wrapper.get("#election-missing-step[role='status']").text();
    expect(submit.attributes("disabled")).toBeDefined();
    expect(submit.attributes("aria-describedby")).toBe("election-missing-step");
    expect(missing()).toBe("Add at least one candidate to your ranking first.");

    await wrapper.get('[data-action="election-add"]').trigger("click");
    expect(submit.attributes("disabled")).toBeDefined();
    expect(missing()).toBe("Enter your voting credential first.");

    await wrapper.get("#election-credential").setValue("cred-1");
    expect(submit.attributes("disabled")).toBeUndefined();
    expect(missing()).toBe("");
  });

  it("opens a candidate's statement and link in place, without touching the ranking", async () => {
    const wrapper = await mountBallot({
      candidates: [
        { id: 11, username: "alice", full_name: "alice", description: "I run a mirror.", url: "https://example.org/me" },
        { id: 12, username: "bob", full_name: "bob", description: "", url: "" },
      ],
    });
    const ranking = () => wrapper.get<HTMLInputElement>("#election-ranking-input").element.value;
    const toggle = () => wrapper.get("[data-candidate-statement-toggle]");
    const panel = () => wrapper.get(`#${toggle().attributes("aria-controls")}`);
    // A click report may carry an element's id, which must not say whose statement was open.
    expect(toggle().attributes("aria-controls")).not.toContain("11");
    expect(toggle().attributes("aria-controls")).not.toContain("12");
    await wrapper.get('[data-action="election-add"][data-candidate-id="12"]').trigger("click");

    // Only a candidate with something to read opens.
    expect(wrapper.findAll("[data-candidate-statement-toggle]")).toHaveLength(1);
    expect(toggle().attributes("aria-expanded")).toBe("false");
    expect(panel().attributes("style")).toContain("display: none");

    await toggle().trigger("click");

    expect(toggle().attributes("aria-expanded")).toBe("true");
    expect(panel().attributes("style") ?? "").not.toContain("display: none");
    expect(panel().text()).toContain("I run a mirror.");
    // A new tab: following the link here would lose the ranking.
    expect(panel().get('a[href="https://example.org/me"]').attributes("target")).toBe("_blank");
    expect(ranking()).toBe("12");

    // It stays open where the candidate goes.
    await wrapper.get('[data-action="election-add"][data-candidate-id="11"]').trigger("click");
    expect(wrapper.get("#election-ranking-list [data-candidate-statement-toggle]").attributes("aria-expanded")).toBe("true");
  });

  it.each([
    ["has passed", "2026-04-10T10:00:00+00:00", true],
    ["is still ahead", "2999-04-10T10:00:00+00:00", false],
  ])("says voting is still open only when the end date %s", async (_label, endDatetime, shown) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({
      election: {
        id: 1,
        name: "Board election",
        start_datetime: "2026-04-01T10:00:00+00:00",
        end_datetime: endDatetime,
        can_submit_vote: true,
        voter_votes: 2,
      },
      vote_weight_breakdown: [],
      candidates: [{ id: 11, username: "alice", full_name: "Alice User" }],
    }))));
    const wrapper = mount(ElectionVotePage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    const notice = wrapper.find("[data-election-deadline-passed]");
    expect(notice.exists()).toBe(shown);
    if (shown) {
      expect(notice.text()).toContain("Voting was scheduled to end at Apr 10, 2026, 10:00 UTC");
      expect(notice.text()).toContain("is still open");
    }
  });

  // The server reads this body to record a real ballot: it must not change with the page's layout.
  it.each([
    [
      "the buttons",
      async (wrapper: VueWrapper) => {
        await wrapper.get('[data-action="election-add"][data-candidate-id="11"]').trigger("click");
        await wrapper.get('[data-action="election-add"][data-candidate-id="12"]').trigger("click");
        const up = wrapper.findAll("#election-ranking-list button").filter((button) => button.text() === "↑");
        await up[1].trigger("click");
      },
      '{"credential_public_id":"cred-1","ranking":[12,11],"ranking_usernames":""}',
    ],
    [
      "typed usernames",
      async (wrapper: VueWrapper) => {
        await wrapper.get('input[name="ranking_usernames"]').setValue("  bob, alice ");
      },
      '{"credential_public_id":"cred-1","ranking":[],"ranking_usernames":"bob, alice"}',
    ],
  ])("sends exactly this request body when ranking with %s", async (_way, rank, body) => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({
        election: {
          id: 1,
          name: "Board election",
          start_datetime: "2026-04-01T10:00:00+00:00",
          end_datetime: "2026-04-10T10:00:00+00:00",
          can_submit_vote: true,
          voter_votes: 1,
        },
        vote_weight_breakdown: [],
        candidates: [
          { id: 11, username: "alice", full_name: "Alice User" },
          { id: 12, username: "bob", full_name: "Bob User" },
        ],
      })))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: false, error: "no" }), { status: 400 }));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(ElectionVotePage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    await rank(wrapper);
    await wrapper.get("#election-credential").setValue(" cred-1 ");
    await wrapper.get("#election-vote-form").trigger("submit.prevent");
    await flushPromises();

    expect(fetchMock.mock.calls[1][0]).toBe("/api/v1/elections/1/vote/submit");
    expect((fetchMock.mock.calls[1][1] as RequestInit).body).toBe(body);
    // A refused ballot says why.
    expect(wrapper.get("#election-vote-result").text()).toBe("no");
  });

  it("shows an explicit ballot receipt email fallback message when email delivery is unavailable", async () => {
    document.cookie = "csrftoken=test-token; path=/";
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            election: {
              id: 1,
              name: "Board election",
              start_datetime: "2026-04-01T10:00:00+00:00",
              end_datetime: "2026-04-10T10:00:00+00:00",
              can_submit_vote: true,
              voter_votes: 1,
            },
            vote_weight_breakdown: [],
            candidates: [{ id: 11, username: "alice", full_name: "Alice User" }],
          }),
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            ok: true,
            election_id: 1,
            receipt_sent_to: null,
            ballot_hash: "receipt-123",
            nonce: "nonce-123",
            previous_chain_hash: "prev-123",
            chain_hash: "chain-123",
          }),
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(ElectionVotePage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    await wrapper.get('button.btn-outline-primary').trigger("click");
    await wrapper.get("#election-credential").setValue("cred-1");
    await wrapper.get("#election-vote-form").trigger("submit.prevent");
    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("Your vote was recorded. (A ballot receipt email could not be sent.)");
  });

  it("copies the receipt through the selection fallback when clipboard API is unavailable", async () => {
    document.cookie = "csrftoken=test-token; path=/";
    Object.defineProperty(document, "execCommand", { configurable: true, value: vi.fn(() => true) });
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            election: {
              id: 1,
              name: "Board election",
              start_datetime: "2026-04-01T10:00:00+00:00",
              end_datetime: "2026-04-10T10:00:00+00:00",
              can_submit_vote: true,
              voter_votes: 1,
            },
            vote_weight_breakdown: [],
            candidates: [{ id: 11, username: "alice", full_name: "Alice User" }],
          }),
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            ok: true,
            election_id: 1,
            receipt_sent_to: "voter@example.com",
            ballot_hash: "receipt-123",
            nonce: "nonce-123",
            previous_chain_hash: "prev-123",
            chain_hash: "chain-123",
          }),
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(ElectionVotePage, { props: { bootstrap }, attachTo: document.body });
    await flushPromises();
    await flushPromises();

    await wrapper.get('button.btn-outline-primary').trigger("click");
    await wrapper.get("#election-credential").setValue("cred-1");
    await wrapper.get("#election-vote-form").trigger("submit.prevent");
    await flushPromises();
    await flushPromises();
    await wrapper.get("#election-receipt-copy").trigger("click");
    await flushPromises();

    expect(document.execCommand).toHaveBeenCalledWith("copy");
    expect(wrapper.text()).toContain("Ballot receipt code copied to clipboard.");
  });

  it("selects the visible receipt for manual copying when clipboard copy fails", async () => {
    document.cookie = "csrftoken=test-token; path=/";
    Object.defineProperty(document, "execCommand", { configurable: true, value: vi.fn(() => false) });
    const selectMock = vi.spyOn(HTMLTextAreaElement.prototype, "select").mockImplementation(() => {});
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            election: {
              id: 1,
              name: "Board election",
              start_datetime: "2026-04-01T10:00:00+00:00",
              end_datetime: "2026-04-10T10:00:00+00:00",
              can_submit_vote: true,
              voter_votes: 1,
            },
            vote_weight_breakdown: [],
            candidates: [{ id: 11, username: "alice", full_name: "Alice User" }],
          }),
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            ok: true,
            election_id: 1,
            receipt_sent_to: "voter@example.com",
            ballot_hash: "receipt-123",
            nonce: "nonce-123",
            previous_chain_hash: "prev-123",
            chain_hash: "chain-123",
          }),
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(ElectionVotePage, { props: { bootstrap }, attachTo: document.body });
    await flushPromises();
    await flushPromises();

    await wrapper.get('button.btn-outline-primary').trigger("click");
    await wrapper.get("#election-credential").setValue("cred-1");
    await wrapper.get("#election-vote-form").trigger("submit.prevent");
    await flushPromises();
    await flushPromises();
    await wrapper.get("#election-receipt-copy").trigger("click");
    await flushPromises();

    expect(selectMock).toHaveBeenCalled();
    expect(document.execCommand).toHaveBeenCalledWith("copy");
    expect(wrapper.text()).toContain("Copy failed. Please copy the ballot receipt code manually.");
  });

  describe("vote count messages", () => {
    async function mountWithVotes(voterVotes: number | null) {
      vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({
        election: {
          id: 1,
          name: "Board election",
          start_datetime: "2026-04-01T10:00:00+00:00",
          end_datetime: "2026-04-10T10:00:00+00:00",
          can_submit_vote: true,
          voter_votes: voterVotes,
        },
        vote_weight_breakdown: [],
        candidates: [],
      }))));
      const wrapper = mount(ElectionVotePage, { props: { bootstrap } });
      await flushPromises();
      await flushPromises();
      return wrapper.text();
    }

    it.each([
      [1, true, false, false],
      [3, true, true, false],
      [0, false, false, true],
      [null, false, false, false],
    ])("with %s votes", async (voterVotes, hasCount, hasWeightNote, hasIneligible) => {
      const text = await mountWithVotes(voterVotes);
      expect(text.includes("You have")).toBe(hasCount);
      expect(text.includes("applied as extra weight")).toBe(hasWeightNote);
      expect(text.includes("do not appear to be eligible")).toBe(hasIneligible);
    });
  });

  async function mountBallot(
    overrides: Record<string, unknown> = {},
    attachTo?: HTMLElement,
  ): Promise<VueWrapper> {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({
      election: {
        id: 1,
        name: "Board election",
        start_datetime: "2026-04-01T10:00:00+00:00",
        end_datetime: "2026-04-10T10:00:00+00:00",
        can_submit_vote: true,
        voter_votes: 1,
      },
      vote_weight_breakdown: [],
      credential_sent_to: null,
      candidates: [
        { id: 11, username: "alice", full_name: "alice" },
        { id: 12, username: "bob", full_name: "bob" },
      ],
      ...overrides,
    }))));
    const wrapper = mount(ElectionVotePage, { props: { bootstrap }, attachTo });
    await flushPromises();
    await flushPromises();
    return wrapper;
  }

  it("labels the voting window with the viewer's own time", async () => {
    vi.stubEnv("TZ", "Europe/Berlin");

    const wrapper = await mountBallot();

    expect(wrapper.text()).toContain("Start: 12:00 your time (Europe/Berlin)");
    expect(wrapper.text()).toContain("End: 12:00 your time (Europe/Berlin)");
    vi.unstubAllEnvs();
  });

  /** The focused button's accessible name. */
  const focusedName = () => document.activeElement?.getAttribute("aria-label") ?? document.activeElement?.tagName;

  async function press(wrapper: VueWrapper, name: string): Promise<void> {
    const button = wrapper.get(`button[aria-label="${name}"]`);
    (button.element as HTMLElement).focus();
    await button.trigger("click");
    await flushPromises();
  }

  async function mountThree(): Promise<VueWrapper> {
    return mountBallot(
      {
        candidates: [
          { id: 11, username: "alice", full_name: "alice" },
          { id: 12, username: "bob", full_name: "bob" },
          { id: 13, username: "carol", full_name: "carol" },
        ],
      },
      document.body,
    );
  }

  it("leaves the order alone when the first moves up or the last moves down", async () => {
    const wrapper = await mountThree();
    for (const name of ["alice", "bob", "carol"]) {
      await press(wrapper, `Add ${name} to ranking`);
    }

    await press(wrapper, "Move alice up");
    await press(wrapper, "Move carol down");

    expect(wrapper.get<HTMLInputElement>("#election-ranking-input").element.value).toBe("11,12,13");
  });

  it("keeps focus with the candidate added or moved, for the first, a middle and the last one", async () => {
    const wrapper = await mountThree();

    // Nothing to move yet, so the only button left is Remove.
    await press(wrapper, "Add alice to ranking");
    expect(focusedName()).toBe("Remove alice");
    await press(wrapper, "Add bob to ranking");
    expect(focusedName()).toBe("Move bob up");
    await press(wrapper, "Add carol to ranking");
    expect(focusedName()).toBe("Move carol up");

    await press(wrapper, "Move carol up");
    expect(focusedName()).toBe("Move carol up");
    await press(wrapper, "Move carol up");
    expect(focusedName()).toBe("Move carol up");
    await press(wrapper, "Move carol down");
    expect(focusedName()).toBe("Move carol down");
    await press(wrapper, "Move carol down");
    expect(focusedName()).toBe("Move carol down");
    wrapper.unmount();
  });

  it("moves focus to the next candidate after a removal, then the previous one, then Add to ranking", async () => {
    const wrapper = await mountThree();
    await press(wrapper, "Add alice to ranking");
    await press(wrapper, "Add bob to ranking");
    await press(wrapper, "Add carol to ranking");

    await press(wrapper, "Remove alice");
    expect(focusedName()).toBe("Remove bob");
    await press(wrapper, "Remove carol");
    expect(focusedName()).toBe("Remove bob");
    await press(wrapper, "Remove bob");
    expect(focusedName()).toBe("Add bob to ranking");
    wrapper.unmount();
  });

  it.each([
    ["voter@example.com", "It was emailed to voter@example.com. Keep it private."],
    [null, "Paste the credential you received. Keep it private."],
  ])("explains where the credential is when it was sent to %s", async (address, help) => {
    const wrapper = await mountBallot({ credential_sent_to: address });

    const field = wrapper.get("#election-credential").element.parentElement;
    expect(field?.querySelector(".form-text")?.textContent).toBe(help);
  });

  it("lists a candidate either in the ranking or among those still to add", async () => {
    const wrapper = await mountBallot();
    const toAdd = () => wrapper.findAll('[data-action="election-add"]').map((button) => button.attributes("data-candidate-label"));
    const arrows = () => wrapper.findAll('#election-ranking-list button[aria-label^="Move"]').map((button) => button.attributes("aria-label"));

    await wrapper.get('[data-action="election-add"][data-candidate-id="12"]').trigger("click");
    expect(toAdd()).toEqual(["alice"]);
    // One candidate has nowhere to move.
    expect(arrows()).toEqual([]);

    await wrapper.get('[data-action="election-add"][data-candidate-id="11"]').trigger("click");
    expect(toAdd()).toEqual([]);
    expect(arrows()).toEqual(["Move bob up", "Move bob down", "Move alice up", "Move alice down"]);

    await wrapper.get('#election-ranking-list button[aria-label="Move alice up"]').trigger("click");
    expect(arrows()).toEqual(["Move alice up", "Move alice down", "Move bob up", "Move bob down"]);
  });

  // Pressing Enter in a field submits the form; a ballot must be complete to be sent.
  it("sends no ballot without a ranking, or without a credential", async () => {
    const wrapper = await mountBallot();
    const requests = () => vi.mocked(fetch).mock.calls.length;

    await wrapper.get("#election-credential").setValue("cred-1");
    await wrapper.get("#election-vote-form").trigger("submit.prevent");
    await wrapper.get("#election-credential").setValue("  ");
    await wrapper.get('[data-action="election-add"][data-candidate-id="11"]').trigger("click");
    await wrapper.get("#election-vote-form").trigger("submit.prevent");

    // Only the ballot itself was fetched.
    expect(requests()).toBe(1);
  });

  it.each([
    ["is used and removed from the address", "#credential=cred-9", "cred-9", ""],
    ["is left alone when it holds no credential", "#section", "", "#section"],
  ])("a link's fragment %s", async (_case, fragment, credential, remaining) => {
    window.history.replaceState(null, "", `/elections/1/vote/${fragment}`);

    const wrapper = await mountBallot();

    expect(wrapper.get<HTMLInputElement>("#election-credential").element.value).toBe(credential);
    expect(window.location.hash).toBe(remaining);
  });

  it("still fills in the credential when the address cannot be rewritten", async () => {
    window.history.replaceState(null, "", "/elections/1/vote/#credential=cred-9");
    vi.spyOn(window.history, "replaceState").mockImplementation(() => {
      throw new DOMException("denied", "SecurityError");
    });

    const wrapper = await mountBallot();

    expect(wrapper.get<HTMLInputElement>("#election-credential").element.value).toBe("cred-9");
  });

  it("explains a weighted vote on click or focus, naming represented organizations", async () => {
    const wrapper = await mountBallot({
      election: {
        id: 1, name: "Board election", start_datetime: "2026-04-01T10:00:00+00:00",
        end_datetime: "2026-04-10T10:00:00+00:00", can_submit_vote: true, voter_votes: 6,
      },
      vote_weight_breakdown: [
        { votes: 1, membership_type_name: "Individual", org_name: null },
        { votes: 5, membership_type_name: "Gold Sponsor", org_name: "Acme" },
      ],
    });
    const button = wrapper.get("#vote-breakdown-tooltip");
    const shown = () => wrapper.get("#vote-breakdown-tooltip-content").classes().includes("show");

    for (const [open, close] of [["focus", "blur"], ["mouseenter", "mouseleave"], ["click", "click"]] as const) {
      await button.trigger(open);
      expect(shown()).toBe(true);
      await button.trigger(close);
      expect(shown()).toBe(false);
    }
    expect(wrapper.findAll(".vote-breakdown-line").map((line) => line.text().replace(/\s+/g, " "))).toEqual([
      "1:Individual member",
      "+ 5:Representative of Gold Sponsor member (Acme)",
    ]);
    expect(wrapper.get(".vote-breakdown-total").text().replace(/\s+/g, " ")).toBe("6:Total Votes");
  });

  // A receipt on screen after a refusal would read as if the refused ballot had been recorded.
  it("drops the earlier receipt when a new ballot is refused", async () => {
    const wrapper = await mountBallot();
    vi.mocked(fetch)
      .mockResolvedValueOnce(new Response(JSON.stringify({
        ok: true, election_id: 1, receipt_sent_to: "voter@example.com", ballot_hash: "receipt-123",
        nonce: "nonce-123", previous_chain_hash: "prev-123", chain_hash: "chain-123",
      })))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: false, error: "Election is closed." }), { status: 400 }));
    await wrapper.get('[data-action="election-add"][data-candidate-id="11"]').trigger("click");
    await wrapper.get("#election-credential").setValue("cred-1");

    await wrapper.get("#election-vote-form").trigger("submit.prevent");
    await flushPromises();
    expect(wrapper.html()).toContain("receipt-123");
    await wrapper.get("#election-change-vote").trigger("click");

    await wrapper.get("#election-vote-form").trigger("submit.prevent");
    await flushPromises();

    expect(wrapper.get("#election-vote-result").text()).toBe("Election is closed.");
    expect(wrapper.findAll("input").map((input) => input.element.value)).not.toContain("receipt-123");
    expect(wrapper.text()).not.toContain("receipt-123");
  });

  describe("after the vote is recorded", () => {
    const recorded = {
      ok: true, election_id: 1, receipt_sent_to: "voter@example.com", ballot_hash: "receipt-123",
      nonce: "nonce-123", previous_chain_hash: "prev-123", chain_hash: "chain-123",
    };
    const candidates = [
      { id: 11, username: "alice", full_name: "Alice User", description: "", url: "" },
      { id: 12, username: "bob", full_name: "Bob User", description: "", url: "" },
    ];
    const castRanking = (wrapper: VueWrapper) => wrapper.findAll("[data-cast-ranking] li").map((item) => item.text());

    async function add(wrapper: VueWrapper, ...ids: number[]): Promise<void> {
      for (const id of ids) {
        await wrapper.get(`[data-action="election-add"][data-candidate-id="${id}"]`).trigger("click");
      }
    }

    async function submit(wrapper: VueWrapper): Promise<void> {
      vi.mocked(fetch).mockResolvedValueOnce(new Response(JSON.stringify(recorded)));
      await wrapper.get("#election-credential").setValue("cred-1");
      await wrapper.get("#election-vote-form").trigger("submit.prevent");
      await flushPromises();
    }

    async function voted(attachTo?: HTMLElement): Promise<VueWrapper> {
      const wrapper = await mountBallot({ candidates }, attachTo);
      await add(wrapper, 12, 11);
      await submit(wrapper);
      return wrapper;
    }

    it("shows the ranking that was cast, with no form beside it", async () => {
      const wrapper = await voted(document.body);

      expect(wrapper.text()).toContain("Your ranking");
      expect(castRanking(wrapper)).toEqual(["Bob User (bob)", "Alice User (alice)"]);
      expect(wrapper.find("#election-credential").exists()).toBe(false);
      expect(wrapper.find("#election-submit-button").exists()).toBe(false);
      // The list cannot drift away from what was sent.
      expect(wrapper.get('[data-action="election-remove"]').attributes("disabled")).toBeDefined();
      // Screen readers and keyboards land on the answer, not on the button that went.
      expect(document.activeElement?.textContent).toContain("Your vote was recorded.");
      wrapper.unmount();
    });

    it("shows typed usernames as the ranking that was cast", async () => {
      const wrapper = await mountBallot({ candidates });
      await wrapper.get('input[name="ranking_usernames"]').setValue(" BOB, alice ");
      await submit(wrapper);

      expect(castRanking(wrapper)).toEqual(["Bob User (bob)", "Alice User (alice)"]);
    });

    it("shows what was sent even when the ranking changes while it is being sent", async () => {
      const wrapper = await mountBallot({ candidates });
      await add(wrapper, 12, 11);
      let answer: (response: Response) => void = () => {};
      vi.mocked(fetch).mockReturnValueOnce(new Promise<Response>((resolve) => (answer = resolve)));
      await wrapper.get("#election-credential").setValue("cred-1");
      await wrapper.get("#election-vote-form").trigger("submit.prevent");

      await wrapper.get('#election-ranking-list button[aria-label="Remove Bob User (bob)"]').trigger("click");
      answer(new Response(JSON.stringify(recorded)));
      await flushPromises();

      expect(castRanking(wrapper)).toEqual(["Bob User (bob)", "Alice User (alice)"]);
    });

    it("drops the answer to a ballot sent just before the page was left", async () => {
      const wrapper = await mountBallot({ candidates });
      await add(wrapper, 12, 11);
      let answer: (response: Response) => void = () => {};
      vi.mocked(fetch).mockReturnValueOnce(new Promise<Response>((resolve) => (answer = resolve)));
      await wrapper.get("#election-credential").setValue("cred-1");
      await wrapper.get("#election-vote-form").trigger("submit.prevent");

      window.dispatchEvent(new PageTransitionEvent("pagehide", { persisted: true }));
      answer(new Response(JSON.stringify(recorded)));
      await flushPromises();

      expect(wrapper.find("#election-receipt-box").exists()).toBe(false);
      expect(wrapper.html()).not.toContain("receipt-123");
      expect(wrapper.get("#election-submit-button").text()).toBe("Submit vote");
      wrapper.unmount();
    });

    it("copies the ranking and all codes, which go nowhere but the clipboard", async () => {
      const writeText = vi.fn(async (_text: string) => {});
      Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
      const stored = vi.spyOn(Storage.prototype, "setItem");
      const wrapper = await voted();
      const address = window.location.href;

      await wrapper.get("#election-receipt-copy-all").trigger("click");
      await flushPromises();

      expect(writeText).toHaveBeenCalledWith(
        [
          "Board election",
          "",
          "Your ranking",
          "1. Bob User (bob)",
          "2. Alice User (alice)",
          "",
          "Ballot receipt code: receipt-123",
          "Submission nonce: nonce-123",
          "Previous ledger hash: prev-123",
          "Ledger hash: chain-123",
        ].join("\n"),
      );
      expect(wrapper.text()).toContain("Ranking and codes copied to clipboard.");
      // The ballot and the vote: the ranking travels in no other request.
      expect(vi.mocked(fetch).mock.calls).toHaveLength(2);
      expect(stored).not.toHaveBeenCalled();
      expect(window.location.href).toBe(address);
    });

    it("opens the values for copying by hand when the clipboard refuses", async () => {
      Object.defineProperty(document, "execCommand", { configurable: true, value: vi.fn(() => false) });
      const wrapper = await voted();

      await wrapper.get("#election-receipt-copy-all").trigger("click");
      await flushPromises();

      expect(wrapper.get<HTMLDetailsElement>("#election-receipt-details").element.open).toBe(true);
      expect(wrapper.text()).toContain("Copy failed. Please copy the values manually.");
    });

    it("goes back to the ballot with the ranking and credential to change the vote", async () => {
      const wrapper = await voted();

      await wrapper.get("#election-change-vote").trigger("click");

      expect(wrapper.find("#election-receipt-box").exists()).toBe(false);
      expect(wrapper.get<HTMLInputElement>("#election-ranking-input").element.value).toBe("12,11");
      expect(wrapper.get<HTMLInputElement>("#election-credential").element.value).toBe("cred-1");
      expect(wrapper.get("#election-submit-button").text()).toBe("Submit replacement ballot");
      expect(wrapper.get('[data-action="election-remove"]').attributes("disabled")).toBeUndefined();
    });

    // The browser may bring this page back from its cache with Back, after someone signed out.
    it("forgets the ranking, the credential and the receipt when the page is left", async () => {
      const wrapper = await voted();

      window.dispatchEvent(new PageTransitionEvent("pagehide", { persisted: true }));
      await flushPromises();

      expect(castRanking(wrapper)).toEqual([]);
      expect(wrapper.html()).not.toContain("receipt-123");
      expect(wrapper.get<HTMLInputElement>("#election-ranking-input").element.value).toBe("");
      expect(wrapper.get<HTMLInputElement>("#election-credential").element.value).toBe("");
      expect(wrapper.get('input[name="ranking_usernames"]').element).toHaveProperty("value", "");
      expect(wrapper.get("#election-submit-button").text()).toBe("Submit vote");
      wrapper.unmount();
    });

    it("keeps the browser from remembering a typed ranking", async () => {
      const wrapper = await mountBallot({ candidates });

      expect(wrapper.get('input[name="ranking_usernames"]').attributes("autocomplete")).toBe("off");
    });
  });

  it("shows a loading message while the ballot is being fetched", async () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(() => {})));
    const wrapper = mount(ElectionVotePage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.text()).toContain("Loading ballot...");
  });

  it("shows the server's reason when the ballot cannot be loaded", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(
      new Response(JSON.stringify({ ok: false, error: "Accept the code of conduct first." }), { status: 403 }),
    ));
    const wrapper = mount(ElectionVotePage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("Accept the code of conduct first.");
    expect(wrapper.find("#election-vote-form").exists()).toBe(false);
  });

  it("shows a generic message when the ballot request fails without a reason", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValueOnce(new TypeError("network down")));
    const wrapper = mount(ElectionVotePage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("Unable to load the ballot right now.");
  });
});