import { mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { seriesColor } from "../../shared/chartPalette";
import ElectionAuditLogPage from "../ElectionAuditLogPage.vue";
import type { ElectionAuditBootstrap } from "../types";

// A `function`, not an arrow: the chart builder calls it with `new`. `register` is what the sankey module calls on import.
const chartMock = vi.hoisted(() => Object.assign(vi.fn(function () { return { destroy: vi.fn() }; }), { register: vi.fn() }));
vi.mock("../../shared/chart", () => ({ Chart: chartMock }));

// A timer-based flush on purpose: the page queues the Sankey render with setTimeout, and the library's
// flushPromises (setImmediate) would resolve before that timer fires.
function flushPromises(): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, 0);
  });
}

function deferredResponse(): {
  promise: Promise<Response>;
  resolve: (response: Response) => void;
} {
  let resolve!: (response: Response) => void;
  const promise = new Promise<Response>((innerResolve) => {
    resolve = innerResolve;
  });
  return { promise, resolve };
}

const bootstrap: ElectionAuditBootstrap = {
  apiUrl: "/api/v1/elections/1/audit-log",
  summaryApiUrl: "/api/v1/elections/1/audit-summary",
  detailUrl: "/elections/1/",
  algorithmUrl: "/elections/algorithm/1.0/",
  publicBallotsUrl: "/elections/1/public/ballots.json",
  publicAuditUrl: "/elections/1/public/audit.json",
  name: "Board election",
  status: "tallied",
  startDatetime: "2026-04-01T10:00:00+00:00",
  endDatetime: "2026-04-10T10:00:00+00:00",
  numberOfSeats: 2,
  algorithmName: "Meek STV",
  algorithmVersion: "1.0",
  electionId: 1,
  sourceUrl: "https://github.com/AlmaLinux/astra/blob/abc123/",
  verifyBallotHashUrl: "/static/verify-ballot-hash.py",
  verifyBallotChainUrl: "/static/verify-ballot-chain.py",
  verifyAuditLogUrl: "/static/verify-audit-log.py",
  verifyTallyUrl: "/static/verify-tally.py",
};

describe("ElectionAuditLogPage", () => {
  beforeEach(() => {
    chartMock.mockClear();
  });

  afterEach(() => {
    vi.useRealTimers();
    window.history.replaceState(null, "", "/elections/1/audit/");
    document.body.innerHTML = "";
    vi.restoreAllMocks();
  });

  const emptySummary = {
    ballots_cast: 0, votes_cast: 0, quota: null, empty_seats: 0, tally_elected_users: [],
    sankey_flows: [], sankey_elected_nodes: [], sankey_eliminated_nodes: [], candidates: [],
  };

  async function mountTimeline(items: unknown[], { summary = emptySummary, numPages = 1 } = {}) {
    const fetchMock = vi.fn(async (url: string | URL | Request) => {
      if (String(url).includes("audit-summary")) {
        return new Response(JSON.stringify({ summary }));
      }
      const page = Number(new URLSearchParams(String(url).split("?")[1]).get("page") || 1);
      return new Response(JSON.stringify({
        audit_log: { items, pagination: { count: items.length, page, num_pages: numPages, page_size: 60 } },
      }));
    });
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(ElectionAuditLogPage, { props: { bootstrap }, attachTo: document.body });
    await flushPromises();
    await flushPromises();
    return { wrapper, fetchMock };
  }

  function event(event_type: string, payload: Record<string, unknown> = {}, extra: Record<string, unknown> = {}) {
    return { timestamp: "2026-04-10T10:00:00+00:00", event_type, payload, ...extra };
  }

  it("calls a counted election's status what the other election pages call it", () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(() => {})));

    const wrapper = mount(ElectionAuditLogPage, { props: { bootstrap } });

    const status = wrapper.findAll("dt").find((term) => term.text() === "Status")!;
    expect(status.element.nextElementSibling?.textContent?.trim()).toBe("Results");
  });

  it("shows why the audit log could not be loaded, and no timeline", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ok: false, error: "Election not found." }), { status: 404 })));

    const wrapper = mount(ElectionAuditLogPage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("Unable to load the election audit log right now.");
    expect(wrapper.text()).not.toContain("Timeline");
  });

  it("still shows the timeline when the summary cannot be loaded", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string | URL | Request) => (String(url).includes("audit-summary")
      ? new Response("", { status: 500 })
      : new Response(JSON.stringify({ audit_log: { items: [event("tally_completed")], pagination: { count: 1, page: 1, num_pages: 1, page_size: 60 } } })))));

    const wrapper = mount(ElectionAuditLogPage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("Tally completed");
    expect(wrapper.find(".alert-danger").exists()).toBe(false);
    expect(wrapper.find("pre").exists()).toBe(false);
  });

  it("pages through the timeline without fetching the summary again", async () => {
    const { wrapper, fetchMock } = await mountTimeline([event("tally_completed")], { numPages: 2 });
    const urls = () => fetchMock.mock.calls.map(([url]) => String(url)).slice(2);
    // The links above and below the timeline both work.
    const older = () => wrapper.findAll('a[title="Load older timeline events"]');
    const newer = () => wrapper.findAll('a[title="Show newer timeline events"]');

    await older()[0]!.trigger("click");
    await flushPromises();
    expect(window.location.search).toBe("?page=2");
    await newer()[0]!.trigger("click");
    await flushPromises();
    await older()[1]!.trigger("click");
    await flushPromises();
    await newer()[1]!.trigger("click");
    await flushPromises();

    const page2 = `${bootstrap.apiUrl}?page=2`;
    expect(urls()).toEqual([page2, bootstrap.apiUrl, page2, bootstrap.apiUrl]);
    wrapper.unmount();
  });

  it("jumps back to the top of the timeline", async () => {
    const { wrapper } = await mountTimeline([]);
    const scrollIntoView = vi.fn();
    (wrapper.get("#timeline-top").element as HTMLElement).scrollIntoView = scrollIntoView;

    await wrapper.get('a[href="#timeline-top"]').trigger("click");

    expect(window.location.hash).toBe("#timeline-top");
    expect(scrollIntoView).toHaveBeenCalled();
    wrapper.unmount();
  });

  it("copies the whole hash, and nothing for a close recorded without one", async () => {
    const writeText = vi.fn(async () => {});
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    const hash = (letter: string) => letter.repeat(64);
    const { wrapper } = await mountTimeline([
      event("election_started", { genesis_chain_hash: hash("a"), config_manifest_sha256: hash("b") }),
      event("chain_head_checkpoint", { chain_head: hash("c") }),
      event("election_closed", { chain_head: hash("d") }),
      event("election_closed"),
    ]);

    for (const button of wrapper.findAll("button.js-copy-hash")) {
      await button.trigger("click");
    }

    expect(writeText.mock.calls).toEqual([[hash("a")], [hash("b")], [hash("c")], [hash("d")]]);
    expect(wrapper.find(".alert-warning").exists()).toBe(false);
  });

  it.each([
    [
      "election_credentials_delivered", { eligible_voters: 12, emailed: 10, skipped: 1, failures: 1 },
      "Credential emails delivered", "12 eligible voters, 10 emailed, 1 skipped, 1 failed.",
    ],
    ["election_auto_start_failed", { reason: "No candidates." }, "Automatic start refused", "No candidates."],
    [
      "election_auto_end_deferred_quorum", { quorum_percent: 20 },
      "Automatic end deferred: quorum not met", "The scheduled end passed, but the quorum of 20% was not met, so voting stays open.",
    ],
    ["election_close_failed", { error: "Ballot chain is broken." }, "Close failed", "Ballot chain is broken."],
    ["tally_failed", { error: "Weights do not add up." }, "Tally failed", "Weights do not add up."],
    // Entries are kept for good, so one may be of a type or shape this page does not list.
    ["some_later_event", {}, "some later event", ""],
    ["tally_round", { round: 3 }, "Tally round 3", ""],
    ["tally_round", { iteration: 4 }, "Tally iteration 4", ""],
  ])("titles a %s entry (%o) and says what happened", async (eventType, payload, title, sentence) => {
    const { wrapper } = await mountTimeline([event(eventType, payload)]);

    expect(wrapper.text()).toContain(title);
    expect(wrapper.text()).toContain(sentence);
    wrapper.unmount();
  });

  it("shows the turnout a quorum entry recorded", async () => {
    const { wrapper } = await mountTimeline([event("quorum_reached", {
      quorum_percent: 20,
      required_participating_voter_count: 3,
      required_participating_vote_weight_total: 4,
      participating_voter_count: 5,
      participating_vote_weight_total: 6,
      eligible_voter_count: 12,
    })]);

    expect(wrapper.get(".timeline-body dl").findAll("dt, dd").map((cell) => cell.text())).toEqual([
      "Quorum percent", "20%",
      "Voters required", "3",
      "Vote weight required", "4",
      "Voters participated", "5",
      "Vote weight participated", "6",
      "Eligible voters", "12",
    ]);
  });

  it.each([
    [{ credentials_affected: true, emails_scrubbed: false }, ["Credentials anonymized: true", "Emails scrubbed: false"]],
    [{}, []],
  ])("says what a close did to voter data: %j", async (payload, lines) => {
    const { wrapper } = await mountTimeline([event("election_closed", payload)]);

    expect(wrapper.findAll(".timeline-body p").map((line) => line.text()).filter((text) => !text.startsWith("Final chain head"))).toEqual(lines);
  });

  it.each([
    [{ credentials_affected: 7, emails_scrubbed: 9, scrub_anomaly: true }, ["7", "9", "true"]],
    [{ credentials_affected: 0, scrub_anomaly: false }, ["0", "0"]],
  ])("counts what an anonymization changed: %j", async (payload, values) => {
    const { wrapper } = await mountTimeline([event("election_anonymized", payload)]);

    expect(wrapper.findAll(".timeline-body dd").map((cell) => cell.text())).toEqual(values);
  });

  it("tells continuing candidates from eliminated ones, and names a deleted one by number", async () => {
    const row = { retained_total: "1", retention_factor: "1", is_elected: false, is_eliminated: false };
    const { wrapper } = await mountTimeline([event("tally_round", { round: 1 }, {
      round_rows: [
        { ...row, candidate_id: 41, candidate_username: "" },
        { ...row, candidate_id: 42, candidate_username: "bob", is_eliminated: true },
      ],
    })]);

    expect(wrapper.findAll("tbody tr").map((tr) => [tr.findAll("td")[0]!.text(), tr.findAll("td")[3]!.text()])).toEqual([
      ["41", "continuing"],
      ["bob", "eliminated"],
    ]);
  });

  it("gives the Rekor entry number without a link when the log's address is unknown", async () => {
    const { wrapper } = await mountTimeline([
      event("chain_head_checkpoint", { chain_head: "a".repeat(64) }, { rekor: { is_recorded: true, log_id: "uuid-1", endpoint: "", log_index: 77, integrated_time: null } }),
    ]);

    expect(wrapper.get("[data-rekor-status]").text()).toBe("Recorded in Rekor, entry 77.");
    expect(wrapper.find("[data-rekor-status] a").exists()).toBe(false);
  });

  it("stops trying to draw the vote flow when the browser has no canvas", async () => {
    vi.useFakeTimers();
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
    vi.stubGlobal("fetch", vi.fn(async (url: string | URL | Request) => new Response(JSON.stringify(String(url).includes("audit-summary")
      ? { summary: { ...emptySummary, sankey_flows: [{ from: "Voters", to: "alice", flow: 1 }] } }
      : { audit_log: { items: [event("tally_completed")], pagination: { count: 1, page: 1, num_pages: 1, page_size: 60 } } }))));

    mount(ElectionAuditLogPage, { props: { bootstrap }, attachTo: document.body });
    await vi.advanceTimersByTimeAsync(5000);

    expect(chartMock).not.toHaveBeenCalled();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("loads and renders summary and timeline events", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string | URL | Request) => {
        if (String(url).includes("audit-summary")) {
          return new Response(
            JSON.stringify({
              summary: {
                ballots_cast: 12,
                votes_cast: 12,
                quota: "4",
                empty_seats: 0,
                tally_elected_users: [{ username: "alice", full_name: "Alice Example" }],
                sankey_flows: [],
                sankey_elected_nodes: [],
                sankey_eliminated_nodes: [], candidates: [],
              },
            }),
          );
        }
        return new Response(
          JSON.stringify({
            audit_log: {
              items: [
                {
                  timestamp: "2026-04-11T10:15:00+00:00",
                  event_type: "tally_completed",
                  payload: {},
                  elected_users: [{ username: "alice", full_name: "Alice Example" }],
                },
                {
                  timestamp: "2026-04-10T10:00:00+00:00",
                  event_type: "election_started",
                  payload: {
                    genesis_chain_hash: "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
                    candidates: [
                      {
                        id: 1,
                        freeipa_username: "alice",
                        tiebreak_uuid: "00000000-0000-0000-0000-000000000001",
                      },
                    ],
                  },
                },
                {
                  timestamp: "2026-04-10T09:00:00+00:00",
                  event_type: "ballots_submitted_summary",
                  payload: {},
                  ballots_count: 12,
                },
              ],
              pagination: { count: 2, page: 1, num_pages: 1, page_size: 60 },
            },
          }),
        );
      }),
    );

    const wrapper = mount(ElectionAuditLogPage, {
      props: { bootstrap },
      attachTo: document.body,
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("Board election");
    expect(wrapper.text()).toContain("Timeline");
    expect(wrapper.findAll(".time-label").map((label) => label.text())).toEqual(["Apr 11, 2026", "Apr 10, 2026"]);
    expect(wrapper.text()).toContain("Tally completed");
    expect(wrapper.text()).toContain("Genesis chain head:");
    expect(wrapper.text()).toContain("Candidates and tie-break identifiers:");
    expect(wrapper.text()).toContain("00000000-0000-0000-0000-000000000001");
    expect(wrapper.text()).toContain("12 ballots submitted.");
    expect(wrapper.find('a[href="/elections/1/"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/user/alice/"]').exists()).toBe(true);
  });

  it("gives what is needed to verify the election: scripts, exports and the candidate IDs", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string | URL | Request) => {
        if (String(url).includes("audit-summary")) {
          return new Response(
            JSON.stringify({
              summary: {
                ballots_cast: 2,
                votes_cast: 2,
                quota: "1",
                empty_seats: 0,
                tally_elected_users: [],
                sankey_flows: [],
                sankey_elected_nodes: [],
                sankey_eliminated_nodes: [],
                candidates: [
                  { id: 7, username: "alice" },
                  { id: 3, username: "bob" },
                ],
              },
            }),
          );
        }
        return new Response(
          JSON.stringify({ audit_log: { items: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 60 } } }),
        );
      }),
    );

    const wrapper = mount(ElectionAuditLogPage, { props: { bootstrap }, attachTo: document.body });
    await flushPromises();
    await flushPromises();

    const box = wrapper.find("[data-election-audit-verification]");
    expect(box.exists()).toBe(true);
    for (const script of ["verify-ballot-hash.py", "verify-ballot-chain.py", "verify-audit-log.py", "verify-tally.py"]) {
      expect(box.find(`a[href="https://github.com/AlmaLinux/astra/blob/abc123/astra_app/core/static/${script}"]`).exists()).toBe(true);
      expect(box.find(`a[href="/static/${script}"]`).exists()).toBe(true);
    }
    expect(box.find('a[href="/elections/1/public/ballots.json"]').exists()).toBe(true);
    expect(box.find('a[href="/elections/1/public/audit.json"]').exists()).toBe(true);
    const snippet = box.find("pre").text();
    expect(snippet).toContain("election_id = 1");
    expect(snippet).toContain("'Your voting credential for Board election'");
    expect(snippet).toContain('    "alice": 7,\n    "bob": 3,');
  });

  it("renders the timeline before the summary request finishes", async () => {
    const summaryDeferred = deferredResponse();
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string | URL | Request) => {
        if (String(url).includes("audit-summary")) {
          return summaryDeferred.promise;
        }
        return Promise.resolve(
          new Response(
            JSON.stringify({
              audit_log: {
                items: [
                  {
                    timestamp: "2026-04-11T10:15:00+00:00",
                    event_type: "tally_completed",
                    payload: {},
                    elected_users: [{ username: "alice", full_name: "Alice Example" }],
                  },
                ],
                pagination: {
                  count: 1,
                  page: 1,
                  num_pages: 1,
                  page_size: 60,
                },
                },
            }),
          ),
        );
      }),
    );

    const wrapper = mount(ElectionAuditLogPage, {
      props: { bootstrap },
      attachTo: document.body,
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("Board election");
    expect(wrapper.text()).toContain("Timeline");
    expect(wrapper.text()).toContain("Tally completed");
    expect(wrapper.text()).not.toContain("Loading audit log...");
  });

  it("matches the legacy audit-log navigation, summary, and event detail UI", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string | URL | Request) => {
        if (String(url).includes("audit-summary")) {
          return new Response(
            JSON.stringify({
              summary: {
                ballots_cast: 2,
                votes_cast: 2,
                quota: "1.5",
                empty_seats: 1,
                tally_elected_users: [],
                sankey_flows: [],
                sankey_elected_nodes: [],
                sankey_eliminated_nodes: [], candidates: [],
              },
            }),
          );
        }
        return new Response(
          JSON.stringify({
            audit_log: {
              items: [
                {
                  timestamp: "2026-04-11T10:15:00+00:00",
                  event_type: "tally_round",
                  payload: { round: 1, iteration: 2 },
                  summary_text: "Alice met quota.\nTransfer next.",
                  audit_text: "Continuing count.\nAudit line.",
                  round_rows: [
                    {
                      candidate_id: 1,
                      candidate_username: "alice",
                      retained_total: "4.0000",
                      retention_factor: "0.7500",
                      is_elected: true,
                      is_eliminated: false,
                    },
                  ],
                },
                {
                  timestamp: "2026-04-10T09:00:00+00:00",
                  event_type: "ballots_submitted_summary",
                  payload: {},
                  ballot_date: "2026-04-10",
                  ballots_count: 2,
                },
                {
                  timestamp: "2026-04-10T09:30:00+00:00",
                  event_type: "election_closed",
                  payload: { chain_head: "ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff" },
                },
                {
                  timestamp: "2026-04-10T08:00:00+00:00",
                  event_type: "election_end_extended",
                  payload: {
                    previous_end_datetime: "2026-04-09T10:00:00+00:00",
                    new_end_datetime: "2026-04-10T12:00:00+02:00",
                  },
                },
              ],
              pagination: {
                count: 150,
                page: 2,
                num_pages: 3,
                page_size: 60,
              },
            },
          }),
        );
      }),
    );

    const wrapper = mount(ElectionAuditLogPage, {
      props: { bootstrap },
      attachTo: document.body,
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("Apr 1, 2026, 10:00 UTC → Apr 10, 2026, 10:00 UTC");
    // An entry's time sits under its day heading, and names its zone.
    expect(wrapper.findAll(".time").map((time) => time.text())).toContain("10:15:00 UTC");
    expect(wrapper.text()).toContain("Previous endApr 9, 2026, 10:00 UTC");
    expect(wrapper.text()).toContain("New endApr 10, 2026, 10:00 UTC");
    expect(wrapper.find('a[href="/elections/algorithm/1.0/"]').exists()).toBe(true);
    expect(wrapper.text()).toContain("No elected list was recorded.");
    expect(wrapper.find('a[href="/elections/1/audit/"]').text()).toBe("Newer");
    expect(wrapper.find('a[href="/elections/1/audit/?page=3"]').text()).toBe("Load older");
    expect(wrapper.text()).toContain("Retention factor");
    expect(wrapper.text()).toContain("0.7500");
    expect(wrapper.text()).toContain("Tally round 1 (iteration 2)");
    expect(wrapper.text()).toContain("Ballots submitted");
    expect(wrapper.get("#jump-tally-rounds").text()).toContain("Tally round 1");
    expect(wrapper.get('a[href="#jump-tally-rounds"]').text()).toBe("Tally rounds");
    expect(wrapper.find(".timeline-icon.fa-calculator.text-bg-info").exists()).toBe(true);
    expect(wrapper.html()).toMatch(/Alice met quota\.<br[^>]*>Transfer next\./);
    expect(wrapper.html()).toMatch(/Continuing count\.<br[^>]*>Audit line\./);
    expect(wrapper.html().indexOf("Alice met quota.")).toBeLessThan(wrapper.html().indexOf("Retention factor"));
    expect(wrapper.html().indexOf("Continuing count.")).toBeGreaterThan(wrapper.html().indexOf("0.7500"));
    // Managers get a per-day count only: no ballot hashes or times.
    expect(wrapper.text()).not.toContain("Show ballot hashes");
    expect(wrapper.find('button[title="Copy final chain head"]').exists()).toBe(true);
    // Without any way to copy, the page says so instead of opening a browser prompt.
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined });
    Object.defineProperty(document, "execCommand", { configurable: true, value: vi.fn(() => false) });
    const prompt = vi.spyOn(window, "prompt").mockImplementation(() => null);
    await wrapper.get('button[title="Copy final chain head"]').trigger("click");
    await flushPromises();
    expect(prompt).not.toHaveBeenCalled();
    expect(wrapper.text()).toContain("Could not copy to the clipboard. Select the text and copy it manually.");
    expect(wrapper.find('a[href="#timeline-top"]').text()).toBe("Back to top");
    expect(wrapper.find("i.timeline-icon.fas.fa-clock.text-bg-secondary").exists()).toBe(true);
  });

  it("shows what each attested entry, checkpoint and Rekor row says, and 2.0 numbers in full", async () => {
    const rekor = { is_recorded: true, log_id: "uuid-1", endpoint: "https://rekor.example", log_index: 77, integrated_time: "2026-04-10T10:00:05+00:00" };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string | URL | Request) => {
        if (String(url).includes("audit-summary")) {
          return new Response(JSON.stringify({ summary: { ballots_cast: 0, votes_cast: 0, quota: null, empty_seats: 0, tally_elected_users: [], sankey_flows: [], sankey_elected_nodes: [], sankey_eliminated_nodes: [], candidates: [] } }));
        }
        return new Response(
          JSON.stringify({
            audit_log: {
              items: [
                { timestamp: "2026-04-12T09:00:00+00:00", event_type: "rekor_attestation_failed", payload: {} },
                { timestamp: "2026-04-11T12:00:00+00:00", event_type: "chain_head_checkpoint", payload: { chain_head: "abcdef0123456789abcdef0123456789" }, rekor: { is_recorded: false } },
                { timestamp: "2026-04-10T10:30:00+00:00", event_type: "tally_round", payload: { round: 1, iteration: 1, quota: "2.500000001" }, round_rows: [{ candidate_id: 1, candidate_username: "alice", retained_total: "1.999999996", retention_factor: "0.500000001", is_elected: false, is_eliminated: true }] },
                { timestamp: "2026-04-10T10:00:00+00:00", event_type: "election_started", payload: { chain_version: 2, config_manifest_sha256: "d".repeat(64), number_of_seats: 2, quorum: 20, candidates: [{ id: 1, freeipa_username: "alice", tiebreak_uuid: "00000000-0000-0000-0000-000000000001" }] }, rekor },
                { timestamp: "2026-04-10T09:00:00+00:00", event_type: "rekor_attestation_disabled", payload: {} },
              ],
              pagination: { count: 5, page: 1, num_pages: 1, page_size: 60 },
            },
          }),
        );
      }),
    );

    const wrapper = mount(ElectionAuditLogPage, {
      props: { bootstrap: { ...bootstrap, algorithmVersion: "2.0" } },
      attachTo: document.body,
    });

    await flushPromises();
    await flushPromises();

    const text = wrapper.text();
    // Version 2.0 shows the published 9-decimal numbers unrounded, so a decided elimination never looks like a tie.
    expect(text).toContain("2.500000001");
    expect(text).toContain("1.999999996");
    expect(text).toContain("Drawn when the election started");
    // The two Rekor rows have a title and a sentence instead of a raw event name and an empty box.
    expect(text).toContain("Public log attempt failed");
    expect(text).toContain("Not recorded in the public log");
    expect(text).toContain("was not configured when this election started");
    expect(text).not.toContain("rekor attestation");
    expect(text).toContain("Chain head at 12:00:00 UTC");
    expect(wrapper.find('button[title="Copy chain head"]').exists()).toBe(true);
    expect(text).toContain("Quota at this step: 2.5000");
    expect(text).toContain("Configuration digest");
    expect(text).toContain("2 / 20%");
    // Recorded entries link to the Rekor entry; an attested type without one says so.
    const link = wrapper.find('[data-rekor-status] a[href="https://rekor.example/api/v1/log/entries/uuid-1"]');
    expect(link.text()).toBe("77");
    expect(text).toContain("Recorded in Rekor on Apr 10, 2026, entry 77.");
    expect(text).toContain("Not yet recorded in Rekor.");
  });

  it("keeps the 4 decimals a version 1.0 tally was published with", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string | URL | Request) => {
        if (String(url).includes("audit-summary")) {
          return new Response(JSON.stringify({ summary: { ballots_cast: 8, votes_cast: 8, quota: "2.6666666666666666666666666667", empty_seats: 0, tally_elected_users: [], sankey_flows: [], sankey_elected_nodes: [], sankey_eliminated_nodes: [], candidates: [] } }));
        }
        return new Response(
          JSON.stringify({
            audit_log: {
              items: [
                { timestamp: "2026-04-10T10:30:00+00:00", event_type: "tally_round", payload: { round: 1, iteration: 1, quota: "2.6666666666666666666666666667" }, round_rows: [{ candidate_id: 1, candidate_username: "alice", retained_total: "3.3333333333333333333333333333", retention_factor: "0.8000000000000000000000000001", is_elected: true, is_eliminated: false }] },
              ],
              pagination: { count: 1, page: 1, num_pages: 1, page_size: 60 },
            },
          }),
        );
      }),
    );

    const wrapper = mount(ElectionAuditLogPage, { props: { bootstrap }, attachTo: document.body });

    await flushPromises();
    await flushPromises();

    const text = wrapper.text();
    expect(text).toContain("Quota at this step: 2.6667");
    expect(wrapper.findAll("td.text-end").map((cell) => cell.text())).toEqual(["3.3333", "0.8000"]);
    expect(text).not.toContain("2.66666");
  });

  it("renders the legacy tally-completed Sankey chart container when flow data exists", async () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({} as CanvasRenderingContext2D);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string | URL | Request) => {
        if (String(url).includes("audit-summary")) {
          return new Response(
            JSON.stringify({
              summary: {
                ballots_cast: 3,
                votes_cast: 3,
                quota: "2",
                empty_seats: 1,
                tally_elected_users: [{ username: "alice", full_name: "Alice Example" }],
                sankey_flows: [{ from: "Voters", to: "Round 1 · alice", flow: 3 }],
                sankey_elected_nodes: ["Round 1 · alice"],
                sankey_eliminated_nodes: [], candidates: [],
              },
            }),
          );
        }
        await new Promise((resolve) => {
          setTimeout(resolve, 0);
        });
        return new Response(
          JSON.stringify({
            audit_log: {
              items: [
                {
                  timestamp: "2026-04-11T10:15:00+00:00",
                  event_type: "tally_completed",
                  payload: {},
                  elected_users: [{ username: "alice", full_name: "Alice Example" }],
                },
              ],
              pagination: { count: 1, page: 1, num_pages: 1, page_size: 60 },
            },
          }),
        );
      }),
    );

    const wrapper = mount(ElectionAuditLogPage, {
      props: { bootstrap },
      attachTo: document.body,
    });

    await flushPromises();
    await flushPromises();
    await flushPromises();

    expect(wrapper.text()).toContain("Elected:");
    expect(wrapper.text()).toContain("Empty seats: 1");
    expect(wrapper.find("#tally-sankey-chart").exists()).toBe(true);
    expect(wrapper.find("#tally-sankey-chart").attributes()).toMatchObject({
      "data-sankey-chart": "",
      "aria-label": "Vote flow by round",
      role: "img",
    });
    expect(document.getElementById("tally-sankey-chart")).not.toBeNull();
    expect(chartMock).toHaveBeenCalledOnce();
    const chartCalls = chartMock.mock.calls as unknown[][];
    const chartConfig = chartCalls[0]?.[1] as {
      data: { datasets: Array<{ labels: Record<string, string>; colorFrom: (context: unknown) => string; colorTo: (context: unknown) => string }> };
    };
    const dataset = chartConfig.data.datasets[0];
    expect(dataset.labels).toMatchObject({
      Voters: "AlmaLinux\nCommunity\nVoters",
      "Round 1 · alice": "✓ alice",
    });
    expect(dataset.colorTo({ raw: { to: "Round 1 · alice" } })).toBe(seriesColor(0));
  });

  it("renders the Sankey chart after the audit log finishes when summary data resolves first", async () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({} as CanvasRenderingContext2D);
    const auditLogResponse = deferredResponse();
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string | URL | Request) => {
        if (String(url).includes("audit-summary")) {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                summary: {
                  ballots_cast: 3,
                  votes_cast: 3,
                  quota: "2",
                  empty_seats: 1,
                  tally_elected_users: [{ username: "alice", full_name: "Alice Example" }],
                  sankey_flows: [{ from: "Voters", to: "Round 1 · alice", flow: 3 }],
                  sankey_elected_nodes: ["Round 1 · alice"],
                  sankey_eliminated_nodes: [], candidates: [],
                },
              }),
            ),
          );
        }
        return auditLogResponse.promise;
      }),
    );

    const wrapper = mount(ElectionAuditLogPage, {
      props: { bootstrap },
      attachTo: document.body,
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.find("#tally-sankey-chart").exists()).toBe(false);
    expect(chartMock).not.toHaveBeenCalled();

    auditLogResponse.resolve(
      new Response(
        JSON.stringify({
          audit_log: {
            items: [
              {
                timestamp: "2026-04-11T10:15:00+00:00",
                event_type: "tally_completed",
                payload: {},
                elected_users: [{ username: "alice", full_name: "Alice Example" }],
              },
            ],
            pagination: { count: 1, page: 1, num_pages: 1, page_size: 60 },
          },
        }),
      ),
    );

    await flushPromises();
    await flushPromises();

    expect(wrapper.find("#tally-sankey-chart").exists()).toBe(true);
    expect(chartMock).toHaveBeenCalledOnce();
  });

  it("retries Sankey rendering when the canvas has no 2D context yet", async () => {
    vi.useFakeTimers();
    const getContext = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string | URL | Request) => {
        if (String(url).includes("audit-summary")) {
          return new Response(
            JSON.stringify({
              summary: {
                ballots_cast: 3,
                votes_cast: 3,
                quota: "2",
                empty_seats: 1,
                tally_elected_users: [{ username: "alice", full_name: "Alice Example" }],
                sankey_flows: [{ from: "Voters", to: "Round 1 · alice", flow: 3 }],
                sankey_elected_nodes: ["Round 1 · alice"],
                sankey_eliminated_nodes: [], candidates: [],
              },
            }),
          );
        }
        return new Response(
          JSON.stringify({
            audit_log: {
              items: [
                {
                  timestamp: "2026-04-11T10:15:00+00:00",
                  event_type: "tally_completed",
                  payload: {},
                  elected_users: [{ username: "alice", full_name: "Alice Example" }],
                },
              ],
              pagination: { count: 1, page: 1, num_pages: 1, page_size: 60 },
            },
          }),
        );
      }),
    );

    const wrapper = mount(ElectionAuditLogPage, {
      props: { bootstrap },
      attachTo: document.body,
    });

    await vi.advanceTimersByTimeAsync(0);
    await Promise.resolve();

    expect(wrapper.find("#tally-sankey-chart").exists()).toBe(true);
    expect(chartMock).not.toHaveBeenCalled();

    getContext.mockReturnValue({} as CanvasRenderingContext2D);

    await vi.advanceTimersByTimeAsync(50);
    await Promise.resolve();

    expect(chartMock).toHaveBeenCalledOnce();
  });

  it("uses hash jump links as local anchors without reloading audit data", async () => {
    const scrollIntoView = vi.fn();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string | URL | Request) => {
        if (String(url).includes("audit-summary")) {
          return new Response(
            JSON.stringify({
              summary: {
                ballots_cast: 0,
                votes_cast: 0,
                quota: null,
                empty_seats: 0,
                tally_elected_users: [],
                sankey_flows: [],
                sankey_elected_nodes: [],
                sankey_eliminated_nodes: [], candidates: [],
              },
            }),
          );
        }

        return new Response(
          JSON.stringify({
            audit_log: {
              items: [
                {
                  timestamp: "2026-04-11T10:15:00+00:00",
                  event_type: "tally_completed",
                  payload: {},
                  elected_users: [],
                },
              ],
              pagination: { count: 1, page: 1, num_pages: 1, page_size: 60 },
            },
          }),
        );
      }),
    );

    const wrapper = mount(ElectionAuditLogPage, {
      props: { bootstrap },
      attachTo: document.body,
    });

    await flushPromises();
    await flushPromises();

    const target = wrapper.get("#jump-tally-completed").element as HTMLElement;
    target.scrollIntoView = scrollIntoView;
    await wrapper.get('a[href="#jump-tally-completed"]').trigger("click");

    expect(fetch).toHaveBeenCalledTimes(2);
    expect(window.location.hash).toBe("#jump-tally-completed");
    expect(scrollIntoView).toHaveBeenCalledWith({ block: "start", behavior: "smooth" });

    wrapper.unmount();
  });
});