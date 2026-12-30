import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import ElectionsPage from "../../elections/ElectionsPage.vue";
import { expectBroughtIntoView, watchScroll } from "../../shared/__tests__/confirmationSupport";
import { seriesColor } from "../../shared/chartPalette";
import ElectionDetailSummaryPage from "../ElectionDetailSummaryPage.vue";
import type { ElectionDetailBootstrap, ElectionInfoPayload, ElectionManageUrls } from "../types";

// A `function`, not an arrow: the page calls it with `new`.
const chartMock = vi.hoisted(() => vi.fn(function () { return { destroy: vi.fn() }; }));
vi.mock("../../shared/chart", () => ({ Chart: chartMock }));

const bootstrap: ElectionDetailBootstrap = {
  infoApiUrl: "/api/v1/elections/1/detail",
  candidatesApiUrl: "/api/v1/elections/1/candidates",
  voteUrl: "/elections/1/vote/",
  membershipRequestUrl: "/membership/request/",
  auditLogUrl: "/elections/1/audit/",
  publicBallotsUrl: "/elections/1/public/ballots.json",
  publicAuditUrl: "/elections/1/public/audit.json",
  manage: null,
};

const emptyCandidatesResponse = {
  candidates: {
    items: [],
    pagination: {
      count: 0,
      page: 1,
      num_pages: 1,
      page_size: 30,
    },
  },
};

function openElection(overrides: Partial<ElectionInfoPayload> = {}): ElectionInfoPayload {
  return {
    id: 1,
    name: "Board election",
    description: "",
    url: "",
    status: "open",
    start_datetime: "2026-04-01T10:00:00+00:00",
    end_datetime: "2026-04-10T10:00:00+00:00",
    viewer_timezone: "UTC",
    number_of_seats: 1,
    quorum: 10,
    algorithm_name: "Meek STV (PR Foundation reference rule, with exclusion groups)",
    algorithm_version: "2.0",
    eligible_group_cn: "voters",
    can_vote: false,
    credential_sent_to: null,
    credential_issued_at: null,
    has_voted: false,
    eligibility_min_membership_age_days: 30,
    show_turnout_chart: false,
    turnout_stats: null,
    turnout_rows: [],
    exclusion_groups: [],
    election_is_finished: false,
    tally_winners: [],
    empty_seats: 0,
    ...overrides,
  };
}

const manage: ElectionManageUrls = {
  extendApiUrl: "/api/v1/elections/1/extend-end",
  concludeApiUrl: "/api/v1/elections/1/conclude",
  autoEndApiUrl: "/api/v1/elections/1/auto-end",
  tallyApiUrl: "/api/v1/elections/1/tally",
  startApiUrl: "/api/v1/elections/1/start",
  startPreviewApiUrl: "/api/v1/elections/1/start-preview",
  startProgressApiUrl: "/api/v1/elections/1/mail-progress?kind=start",
  autoStartApiUrl: "/api/v1/elections/1/auto-start",
  reminderProgressApiUrl: "/api/v1/elections/1/mail-progress?kind=reminder",
  eligibleVotersApiUrl: "/api/v1/elections/1/eligible-voters",
  ineligibleVotersApiUrl: "/api/v1/elections/1/ineligible-voters",
  sendMailCredentialsApiUrl: "/api/v1/elections/1/send-mail-credentials",
  credentialEmailTemplateApiUrl: "/api/v1/elections/1/credential-email-template",
  credentialEmailPreviewUrl: "/api/v1/elections/1/email-render-preview",
  templateSaveUrlTemplate: null,
  templateSaveAsUrl: null,
};

/** The election API answers with each of `elections` in turn; `others` answers the action endpoints by URL. */
function stubManagerFetch(elections: ElectionInfoPayload[], others: Record<string, object>) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url === bootstrap.infoApiUrl) {
      return new Response(JSON.stringify({ election: elections.length > 1 ? elections.shift() : elections[0] }));
    }
    if (url in others) {
      return new Response(JSON.stringify(others[url]));
    }
    if (url.startsWith(manage.eligibleVotersApiUrl)) {
      return new Response(JSON.stringify({
        eligible_voters: { items: [], usernames: [], pagination: emptyCandidatesResponse.candidates.pagination, pending_voter_count: 0 },
      }));
    }
    return new Response(JSON.stringify(emptyCandidatesResponse));
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function infoCallCount(fetchMock: ReturnType<typeof vi.fn>): number {
  return fetchMock.mock.calls.filter(([input]) => String(input) === bootstrap.infoApiUrl).length;
}

function actionButton(label: string): HTMLButtonElement {
  const button = [...document.querySelectorAll<HTMLButtonElement>("[data-election-detail-actions] button")]
    .find((candidate) => candidate.textContent?.trim() === label);
  if (button === undefined) {
    throw new Error(`No "${label}" action.`);
  }
  return button;
}

async function confirmByName(idPrefix: string): Promise<void> {
  const confirm = document.querySelector<HTMLInputElement>(`#${idPrefix}-confirm`);
  if (confirm === null) {
    throw new Error(`The ${idPrefix} modal did not open.`);
  }
  confirm.value = "Board election";
  confirm.dispatchEvent(new Event("input"));
  await flushPromises();
  document.querySelector(`#${idPrefix}-election-modal form`)?.dispatchEvent(new Event("submit", { cancelable: true }));
  await flushPromises();
  await flushPromises();
  await flushPromises();
}

async function mountManagerPage() {
  const wrapper = mount(ElectionDetailSummaryPage, {
    props: { bootstrap: { ...bootstrap, manage } },
    attachTo: document.querySelector<HTMLElement>("[data-test-mount-root]") ?? undefined,
  });
  await flushPromises();
  await flushPromises();
  return wrapper;
}

const originalLocation = window.location;

describe("ElectionDetailSummaryPage", () => {
  let reload: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    chartMock.mockClear();
    document.body.innerHTML = [
      "<div data-test-mount-root></div>",
      "<div data-election-detail-actions></div>",
      "<div data-election-detail-counting></div>",
      '<div class="row" data-election-detail-wide-sections></div>',
      "<div data-election-detail-voters></div>",
    ].join("");
    // Lifecycle actions must update the page in place; any reload is a failure.
    reload = vi.fn();
    Object.defineProperty(window, "location", {
      configurable: true,
      value: { href: "http://localhost/elections/1/", pathname: "/elections/1/", search: "", reload },
    });
  });

  afterEach(() => {
    Object.defineProperty(window, "location", { configurable: true, value: originalLocation });
    document.body.innerHTML = "";
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("labels the voting window with the viewer's own time", async () => {
    vi.stubEnv("TZ", "Europe/Berlin");
    stubManagerFetch([openElection()], {});

    const wrapper = await mountManagerPage();

    expect(wrapper.text()).toContain("Start: 12:00 your time (Europe/Berlin)");
    expect(wrapper.text()).toContain("End: 12:00 your time (Europe/Berlin)");
    vi.unstubAllEnvs();
  });

  it("starts the election and updates the page in place", async () => {
    const fetchMock = stubManagerFetch(
      [
        openElection({ status: "draft", auto_start_enabled: false, auto_end_enabled: false }),
        openElection({ end_datetime: "2999-04-10T10:00:00+00:00", auto_start_enabled: false, auto_end_enabled: false }),
      ],
      {
        [manage.startPreviewApiUrl]: {
          ok: true,
          start_preview: { election_name: "Board election", number_of_seats: 1, candidate_count: 1, eligible_voter_count: 2, fillable_seat_count: 1 },
        },
        [manage.startApiUrl]: {
          ok: true,
          mail_progress: { state: "done", total: 2, processed: 2, emailed: 2, skipped: 0, failures: 0, delivered: 0, pending_delivery: 2, delivery_failed: 0, message: "" },
        },
      },
    );
    const wrapper = await mountManagerPage();
    expect(wrapper.text()).toContain("Draft");
    // Only version 2.0 can be recounted with an independent program.
    expect(document.querySelector("[data-election-detail-counting]")?.textContent).toContain(
      "every step of the count are published, and anyone can recount them with an independent program. The audit log",
    );
    // Credential emails only go out once the election is open.
    expect(document.querySelector("[data-election-detail-voters] [data-election-eligible-voters-vue-root]")).not.toBeNull();
    expect(document.querySelector("[data-election-credential-resend-vue-root]")).toBeNull();

    actionButton("Start Election").click();
    await flushPromises();
    document.querySelector<HTMLButtonElement>("#start-election-submit")?.click();
    await flushPromises();
    await flushPromises();
    document.querySelector<HTMLButtonElement>("[data-mail-progress-continue]")?.click();
    await flushPromises();
    await flushPromises();

    expect(reload).not.toHaveBeenCalled();
    expect(infoCallCount(fetchMock)).toBe(2);
    expect(wrapper.text()).toContain("Open");
    expect(actionButton("Extend election")).toBeDefined();
    expect(document.querySelector("[data-election-detail-voters] [data-election-credential-resend-vue-root]")).not.toBeNull();
  });

  it.each([
    ["closed", "Election closed."],
    ["tallied", "Election closed and tallied."],
  ])("concludes the election (%s) and updates the page in place", async (status, message) => {
    const fetchMock = stubManagerFetch(
      [
        openElection({ auto_start_enabled: false, auto_end_enabled: false }),
        openElection({ status: "closed", election_is_finished: true, auto_start_enabled: false, auto_end_enabled: false }),
      ],
      { [manage.concludeApiUrl]: { ok: true, election: { id: 1, status }, tally_error: null } },
    );
    const scroll = watchScroll();
    const wrapper = await mountManagerPage();

    actionButton("Conclude election").click();
    await flushPromises();
    await confirmByName("conclude");

    expect(reload).not.toHaveBeenCalled();
    expect(infoCallCount(fetchMock)).toBe(2);
    expect(wrapper.text()).toContain("Closed");
    expect(actionButton("Tally election")).toBeDefined();
    const line = wrapper.get('[role="status"] > .alert-success');
    expect(line.text()).toBe(message);
    expectBroughtIntoView(line.element, scroll);
  });

  it("tallies the election and updates the page in place", async () => {
    const fetchMock = stubManagerFetch(
      [
        openElection({ status: "closed", election_is_finished: true, auto_start_enabled: false, auto_end_enabled: false }),
        openElection({
          status: "tallied",
          election_is_finished: true,
          tally_winners: [{ username: "alice", full_name: "Alice Example" }],
          auto_start_enabled: false,
          auto_end_enabled: false,
        }),
      ],
      { [manage.tallyApiUrl]: { ok: true, election: { id: 1, status: "tallied" } } },
    );
    const wrapper = await mountManagerPage();

    actionButton("Tally election").click();
    await flushPromises();
    await confirmByName("tally");

    expect(reload).not.toHaveBeenCalled();
    expect(infoCallCount(fetchMock)).toBe(2);
    expect(wrapper.get("[data-election-detail-status-card] .badge").text()).toBe("Results");
    expect(document.querySelector("[data-election-detail-wide-sections]")?.textContent).toContain("Alice Example");
    expect(wrapper.get('[role="status"] > .alert-success').text()).toBe("Election tallied.");
  });

  const AHEAD = "2999-04-10T10:00:00+00:00";
  const PASSED = "2026-04-10T10:00:00+00:00";
  const COMMITTEE = "The election committee will conclude it, or extend it if too few people voted.";

  it.each([
    ["open", AHEAD, false, "Open", null],
    ["open", PASSED, false, "Past end date", `Voting has ended. ${COMMITTEE}`],
    // Ballots are still accepted until the election is closed, so a voter isn't told otherwise.
    ["open", PASSED, true, "Past end date", `The end date has passed, but you can still vote. ${COMMITTEE}`],
    ["closed", PASSED, false, "Closed", "Voting is closed. The results appear here once the votes are counted."],
    ["tallied", PASSED, false, "Results", null],
  ])("shows the list's status and its explanation (%s, ends %s, can vote: %s)", async (status, end, canVote, label, sentence) => {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/v1/elections") {
        return new Response(JSON.stringify({
          items: [{
            id: 1, name: "Board election", description: "", status, can_vote: false, has_voted: false,
            start_datetime: "2026-04-01T10:00:00+00:00", end_datetime: end,
          }],
          pagination: { count: 1, page: 1, num_pages: 1, page_size: 30 },
        }));
      }
      return new Response(JSON.stringify(url === bootstrap.infoApiUrl
        ? { election: openElection({ status, end_datetime: end, can_vote: canVote }) }
        : emptyCandidatesResponse));
    }));
    const list = mount(ElectionsPage, { props: { bootstrap: { apiUrl: "/api/v1/elections", editUrlTemplate: "/e/__election_id__/" } } });
    const page = mount(ElectionDetailSummaryPage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    expect(list.get(".badge").text()).toBe(label);
    const summary = page.get("[data-election-detail-status-card]");
    expect(summary.get(".badge").text()).toBe(label);
    expect(summary.find(".alert").exists() ? summary.get(".alert").text() : null).toBe(sentence);
    list.unmount();
    page.unmount();
  });

  it("loads and renders summary, winners, and candidates", async () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({} as CanvasRenderingContext2D);

    const fetchMock = vi.fn(async (input) => {
      const url = String(input);
      if (url.includes("/detail")) {
        return new Response(
          JSON.stringify({
            election: {
              id: 1,
              name: "Board election",
              description: "Foundation board",
              url: "https://example.org/elections/board",
              status: "tallied",
              start_datetime: "2026-04-01T10:00:00+00:00",
              end_datetime: "2026-04-10T10:00:00+00:00",
              number_of_seats: 2,
              quorum: 10,
              algorithm_name: "Meek STV (High-Precision Variant)",
              algorithm_version: "1.0",
              eligible_group_cn: "board-voters",
              can_vote: false,
              credential_issued_at: null,
              show_turnout_chart: true,
              turnout_stats: {
                participating_voter_count: 12,
                participating_vote_weight_total: 12,
                eligible_voter_count: 20,
                eligible_vote_weight_total: 20,
                required_participating_voter_count: 2,
                required_participating_vote_weight_total: 2,
                quorum_met: true,
                quorum_percent: 10,
                quorum_required: true,
                participating_voter_percent: 60,
                participating_vote_weight_percent: 60,
              },
              turnout_rows: [
                { day: "2026-04-01", count: 2 },
                { day: "2026-04-03", count: 5 },
              ],
              exclusion_groups: [
                {
                  name: "Employees",
                  max_elected: 1,
                  candidates: [
                    { username: "alice", full_name: "Alice Example" },
                    // FreeIPA falls back to the username when there is no full name.
                    { username: "carol", full_name: "carol" },
                  ],
                },
              ],
              election_is_finished: true,
              tally_winners: [{ username: "alice", full_name: "Alice Example" }],
              empty_seats: 1,
            },
          }),
        );
      }
      return new Response(
        JSON.stringify({
          candidates: {
            items: [
              {
                id: 1,
                username: "alice",
                full_name: "Alice Example",
                avatar_url: "/avatars/alice.png",
                description: "Experienced candidate",
                url: "https://example.org/alice",
                nominated_by: "bob",
                nominator_kind: "user",
                nominator_name: "Bob Example",
              },
              {
                id: 2,
                username: "carol",
                full_name: "carol",
                avatar_url: "",
                description: "",
                url: "",
                nominated_by: "org:7",
                nominator_kind: "organization",
                nominator_name: "Acme",
              },
              {
                id: 3,
                username: "dave",
                full_name: "dave",
                avatar_url: "",
                description: "First line\nSecond line",
                url: "",
                nominated_by: "org:9",
                nominator_kind: "organization",
                nominator_name: "",
              },
            ],
            pagination: {
              count: 1,
              page: 1,
              num_pages: 1,
              page_size: 30,
            },
          },
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(ElectionDetailSummaryPage, {
      props: { bootstrap },
      attachTo: document.querySelector<HTMLElement>("[data-test-mount-root]") ?? undefined,
    });

    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(wrapper.text()).toContain("Status");
    expect(wrapper.get("[data-election-detail-status-card] .badge").text()).toBe("Results");
    expect(wrapper.text()).toContain("Apr 1, 2026, 10:00 UTC to Apr 10, 2026, 10:00 UTC");
    const pageText = document.body.textContent ?? "";
    expect(pageText).toContain("Results");
    expect(pageText).toContain("Alice Example");
    expect(pageText).toContain("Experienced candidate");
    expect(pageText).toContain("Bob Example");
    expect(pageText).toContain("Empty seats: 1");
    expect(pageText).toContain("Ballots submitted over time");
    expect(pageText).toContain(
      "Alice Example (alice) and carol belong to the Employees exclusion group: only 1 candidate of the group can be elected.",
    );
    expect(document.querySelector('a[href="/user/alice/"]')).not.toBeNull();
    expect(document.querySelector('a[href="/user/bob/"]')).not.toBeNull();
    // The counting card names the version that counted this election and links its page.
    expect(document.querySelector("[data-election-detail-counting]")?.textContent).toContain(
      "Meek STV (High-Precision Variant), version 1.0",
    );
    expect(document.querySelector("[data-election-detail-counting]")?.textContent).toContain(
      "every step of the count are published. The audit log",
    );
    expect(document.querySelector('[data-election-detail-counting] a[href="/elections/algorithm/1.0/"]')).not.toBeNull();
    const cardText = (card: Element | undefined, selector: string): string =>
      (card?.querySelector(selector)?.textContent ?? "").replace(/\s+/g, " ").trim();
    const candidateCards = [...document.querySelectorAll("[data-candidate-card]")];
    expect(cardText(candidateCards[0], "[data-candidate-name]")).toBe("Alice Example (alice)");
    expect(cardText(candidateCards[0], "[data-candidate-nominator]")).toBe("Nominated by Bob Example (bob)");
    // No "carol (carol)" when FreeIPA has no distinct full name.
    expect(cardText(candidateCards[1], "[data-candidate-name]")).toBe("carol");
    // Organization nominators are named, without a profile link.
    expect(cardText(candidateCards[1], "[data-candidate-nominator]")).toBe("Nominated by Acme");
    expect(candidateCards[1]?.querySelector("[data-candidate-nominator] a")).toBeNull();
    // An organization without a name (deleted since) goes by the stored identifier.
    expect(cardText(candidateCards[2], "[data-candidate-nominator]")).toBe("Nominated by org:9");
    expect(candidateCards[2]?.querySelectorAll("br")).toHaveLength(1);
    expect(document.querySelector("canvas")).not.toBeNull();
    expect(chartMock).toHaveBeenCalledOnce();
    expect(chartMock).toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({
        data: expect.objectContaining({
          labels: [
            "Apr 1, 2026",
            "Apr 2, 2026",
            "Apr 3, 2026",
            "Apr 4, 2026",
            "Apr 5, 2026",
            "Apr 6, 2026",
            "Apr 7, 2026",
            "Apr 8, 2026",
            "Apr 9, 2026",
            "Apr 10, 2026",
          ],
          datasets: [
            expect.objectContaining({
              data: [2, 0, 5, 0, 0, 0, 0, 0, 0, 0],
              backgroundColor: seriesColor(0),
              borderColor: seriesColor(0),
            }),
          ],
        }),
      }),
    );
    expect(wrapper.find("table").exists()).toBe(false);
    const root = wrapper.find("[data-election-detail-vue-root]");
    const statusCard = wrapper.find("[data-election-detail-status-card]");
    expect(statusCard.element.parentElement).toBe(root.element);
    const wideSections = document.querySelector("[data-election-detail-wide-sections]");
    expect(wideSections).not.toBeNull();
    expect(document.querySelector("[data-election-participation-card]")?.parentElement).toBe(wideSections?.children[1]);
    expect(document.querySelector("[data-election-candidates-card]")?.parentElement).toBe(wideSections?.children[2]);
    expect(document.querySelector('img.rounded-circle[src="/avatars/alice.png"]')).not.toBeNull();
  });

  it("uses the viewer timezone and today boundary for open-election zero-ballot charts", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-04-05T01:30:00Z"));
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({} as CanvasRenderingContext2D);

    const fetchMock = vi.fn(async (input) => {
      const url = String(input);
      if (url.includes("/detail")) {
        return new Response(
          JSON.stringify({
            election: {
              id: 1,
              name: "Open election",
              description: "Still in progress",
              url: "https://example.org/elections/open",
              status: "open",
              start_datetime: "2026-04-02T12:00:00+00:00",
              end_datetime: "2026-04-10T12:00:00+00:00",
              viewer_timezone: "America/Los_Angeles",
              number_of_seats: 1,
              quorum: 10,
              eligible_group_cn: "board-voters",
              can_vote: false,
              credential_sent_to: null,
              credential_issued_at: null,
              eligibility_min_membership_age_days: 0,
              show_turnout_chart: true,
              turnout_stats: {
                participating_voter_count: 0,
                participating_vote_weight_total: 0,
                eligible_voter_count: 20,
                eligible_vote_weight_total: 20,
                required_participating_voter_count: 2,
                required_participating_vote_weight_total: 2,
                quorum_met: false,
                quorum_percent: 10,
                quorum_required: true,
                participating_voter_percent: 0,
                participating_vote_weight_percent: 0,
              },
              turnout_rows: [],
              exclusion_groups: [],
              election_is_finished: false,
              tally_winners: [],
              empty_seats: 0,
            },
          }),
        );
      }
      return new Response(
        JSON.stringify({
          candidates: {
            items: [],
            pagination: {
              count: 0,
              page: 1,
              num_pages: 1,
              page_size: 30,
            },
          },
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(ElectionDetailSummaryPage, {
      props: { bootstrap },
    });

    await Promise.resolve();
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(0);

    // The window is in UTC even for a viewer in another zone.
    expect(wrapper.text()).toContain("Apr 2, 2026, 12:00 UTC to Apr 10, 2026, 12:00 UTC");
    expect(chartMock).toHaveBeenCalledOnce();
    expect(chartMock).toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({
        data: expect.objectContaining({
          labels: ["Apr 2, 2026", "Apr 3, 2026", "Apr 4, 2026"],
          datasets: [
            expect.objectContaining({
              data: [0, 0, 0],
            }),
          ],
        }),
      }),
    );
  });

  it("shows a non-http election or candidate URL as text, never as a link", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input) === bootstrap.infoApiUrl) {
        return new Response(JSON.stringify({ election: openElection({ url: "javascript:alert(1)" }) }));
      }
      return new Response(
        JSON.stringify({
          candidates: {
            ...emptyCandidatesResponse.candidates,
            items: [
              {
                id: 1,
                username: "alice",
                full_name: "Alice Example",
                avatar_url: "",
                description: "",
                url: "javascript:alert(2)",
                nominated_by: "bob",
                nominator_kind: "user",
                nominator_name: "Bob Example",
              },
            ],
          },
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(ElectionDetailSummaryPage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    // The candidate list is teleported into the page shell, outside the wrapper.
    expect(wrapper.text()).toContain("javascript:alert(1)");
    expect(document.body.textContent).toContain("javascript:alert(2)");
    expect(document.querySelectorAll('a[href^="javascript:"]')).toHaveLength(0);
  });

  it.each([
    ["the election", bootstrap.infoApiUrl],
    ["the candidates", bootstrap.candidatesApiUrl],
  ])("says so when %s cannot be loaded", async (_what, failing) => {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === failing) {
        return new Response("", { status: 500 });
      }
      return new Response(JSON.stringify(url === bootstrap.infoApiUrl ? { election: openElection() } : emptyCandidatesResponse));
    }));

    const wrapper = mount(ElectionDetailSummaryPage, { props: { bootstrap } });
    await flushPromises();
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("Unable to load election details right now.");
    expect(wrapper.find("[data-election-detail-status-card]").exists()).toBe(false);
  });

  it.each([
    ["draft", "automatic start", "auto_start_enabled", manage.autoStartApiUrl],
    ["open", "automatic end", "auto_end_enabled", manage.autoEndApiUrl],
  ])("shows the new %s election's %s setting without reloading", async (status, label, field, apiUrl) => {
    const fetchMock = stubManagerFetch(
      [openElection({ status, auto_start_enabled: false, auto_end_enabled: false })],
      { [apiUrl]: { ok: true, election: { id: 1, [field]: true } } },
    );
    await mountManagerPage();
    const toggle = () => document.querySelector<HTMLButtonElement>(`[data-election-detail-actions] button[aria-label*="${label}"]`)!;

    toggle().click();
    await flushPromises();
    await flushPromises();

    expect(toggle().getAttribute("aria-pressed")).toBe("true");
    expect(infoCallCount(fetchMock)).toBe(1);
  });

  it.each([
    [["alice"], "alice belong"],
    [["alice", "bob", "carol"], "alice, bob, and carol belong"],
  ])("names the candidates of an exclusion group: %j", async (usernames, sentence) => {
    stubManagerFetch([openElection({
      exclusion_groups: [{ name: "Acme", max_elected: 2, candidates: usernames.map((username) => ({ username, full_name: username })) }],
    })], {});

    await mountManagerPage();

    const messages = [...document.querySelectorAll("[data-election-candidates-card] p")].map((line) => line.textContent);
    expect(messages).toEqual([`${sentence} to the Acme exclusion group: only 2 candidates of the group can be elected.`]);
  });

  it("reloads the election after an extension, without reloading the page", async () => {
    const infoResponses = [
      openElection({ auto_end_enabled: false, auto_start_enabled: false }),
      openElection({ auto_end_enabled: false, auto_start_enabled: false, end_datetime: "2026-04-12T10:00:00+00:00" }),
    ];
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === bootstrap.infoApiUrl) {
        return new Response(JSON.stringify({ election: infoResponses.shift() }));
      }
      if (url === manage.extendApiUrl) {
        return new Response(JSON.stringify({ ok: true, election: { id: 1, end_datetime: "2026-04-12T10:00:00+00:00" } }));
      }
      return new Response(JSON.stringify(emptyCandidatesResponse));
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(ElectionDetailSummaryPage, {
      props: { bootstrap: { ...bootstrap, manage } },
      attachTo: document.querySelector<HTMLElement>("[data-test-mount-root]") ?? undefined,
    });
    await flushPromises();
    await flushPromises();
    expect(wrapper.text()).toContain("Apr 1, 2026, 10:00 UTC to Apr 10, 2026, 10:00 UTC");

    const actions = document.querySelector<HTMLElement>("[data-election-detail-actions]");
    const extendButton = [...(actions?.querySelectorAll("button") ?? [])].find((button) => button.textContent?.trim() === "Extend election");
    extendButton?.click();
    await flushPromises();
    const confirm = document.querySelector<HTMLInputElement>("#extend-confirm");
    if (confirm === null) {
      throw new Error("The extend modal did not open.");
    }
    confirm.value = "Board election";
    confirm.dispatchEvent(new Event("input"));
    await flushPromises();
    document.querySelector("#extend-election-modal form")?.dispatchEvent(new Event("submit", { cancelable: true }));
    await flushPromises();
    await flushPromises();
    await flushPromises();

    expect(fetchMock.mock.calls.filter(([input]) => String(input) === bootstrap.infoApiUrl)).toHaveLength(2);
    expect(wrapper.text()).toContain("Apr 1, 2026, 10:00 UTC to Apr 12, 2026, 10:00 UTC");
    expect(wrapper.get('[role="status"] > .alert-success').text()).toBe("Election extended.");
  });
});