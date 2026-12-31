import { flushPromises, mount, type DOMWrapper, type VueWrapper } from "@vue/test-utils";
import { type ChartConfiguration, LinearScale } from "chart.js";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import MembershipStatsPage from "../MembershipStatsPage.vue";
import type { AccountsPayload, PeriodPayload, RenewalsPayload, TodayPayload } from "../payloads";
import { accountsPayload, periodPayload, renewalsInJune2027, renewalsPayload, todayPayload } from "./mockupPayloads";

const charts: { canvas: HTMLCanvasElement; config: ChartConfiguration }[] = [];

vi.mock("../../shared/chart", () => ({
  Chart: class {
    drawn: (typeof charts)[number];
    constructor(canvas: HTMLCanvasElement, config: ChartConfiguration) {
      this.drawn = { canvas, config };
      charts.push(this.drawn);
    }
    setActiveElements() {}
    update() {}
    destroy() {
      charts.splice(charts.indexOf(this.drawn), 1);
    }
  },
}));

const BOOTSTRAP = {
  todayUrl: "/api/today",
  renewalsUrl: "/api/renewals",
  periodUrl: "/api/period",
  accountsUrl: "/api/accounts",
  requestsUrl: "/membership/requests/",
};

type Answer = object | number;
interface Answers {
  today: Answer;
  renewals: Answer;
  period: Answer | ((query: string) => Answer | Promise<Answer>);
  accounts: Answer;
}

let answers: Answers;
let requested: string[];

function respond(answer: Answer): Response {
  return typeof answer === "number"
    ? new Response(JSON.stringify({ ok: false, error: "no" }), { status: answer })
    : new Response(JSON.stringify(answer));
}

beforeEach(() => {
  answers = { today: todayPayload, renewals: renewalsPayload, period: periodPayload, accounts: accountsPayload };
  requested = [];
  charts.length = 0;
  window.history.replaceState(null, "", "/membership/stats/");
  vi.stubGlobal("fetch", async (url: string) => {
    requested.push(url);
    const [path, query = ""] = url.split("?");
    const name = path.replace("/api/", "") as keyof Answers;
    const answer = answers[name];
    return respond(typeof answer === "function" ? await answer(query) : answer);
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

async function open(bootstrap: Partial<typeof BOOTSTRAP> = {}): Promise<VueWrapper> {
  const page = mount(MembershipStatsPage, {
    props: { bootstrap: { ...BOOTSTRAP, ...bootstrap } },
    attachTo: document.body,
  });
  await flushPromises();
  return page;
}

/** The words as read, with a space between one element's and the next's. */
function text(element: VueWrapper | DOMWrapper<Element>): string {
  const walker = document.createTreeWalker(element.element, NodeFilter.SHOW_TEXT);
  const parts: string[] = [];
  while (walker.nextNode()) {
    parts.push(walker.currentNode.textContent ?? "");
  }
  return parts.join(" ").replace(/\s+/g, " ").trim();
}

function card(page: VueWrapper, title: string): DOMWrapper<Element> {
  const found = page.findAll(".stats-card").find((each) => each.find("h2").text() === title);
  if (!found) {
    throw new Error(`no card "${title}"`);
  }
  return found;
}

function tiles(page: VueWrapper): string[] {
  return page.findAll(".stats-tile").map(text);
}

function button(scope: VueWrapper | DOMWrapper<Element>, label: string): DOMWrapper<Element> {
  const found = scope.findAll("button").find((each) => each.text() === label);
  if (!found) {
    throw new Error(`no button "${label}"`);
  }
  return found;
}

async function press(scope: VueWrapper | DOMWrapper<Element>, label: string): Promise<void> {
  await button(scope, label).trigger("click");
  await flushPromises();
}

function cells(scope: DOMWrapper<Element>): string[][] {
  return scope.findAll("tr").map((row) => row.findAll("th, td").map((cell) => cell.text()));
}

/** The figures of the chart with this accessible name. */
function chartSeries(page: VueWrapper, name: RegExp): [string, number[]][] {
  const chart = charts.find((each) => name.test(each.canvas.getAttribute("aria-label") ?? ""));
  if (!chart) {
    throw new Error(`no chart ${name}`);
  }
  return chart.config.data.datasets.map((dataset) => [dataset.label ?? "", dataset.data as number[]]);
}

function openTip(page: VueWrapper): string {
  const tips = page.findAll(".stats-tip");
  expect(tips.length).toBeLessThanOrEqual(1);
  return tips.length ? tips[0].findAll("span").map(text).join(" / ") : "";
}

describe("the statistics page", () => {
  it("shows the four parts in order with the figures of each API", async () => {
    const page = await open();

    expect(page.findAll("h2").map(text)).toEqual([
      "Renewals by month",
      "Over time",
      "Members",
      "Requests",
      "Who and where, today",
      "From account to member",
      "Country of residence",
      "Sponsorships",
    ]);
    expect(tiles(page)).toEqual([
      "Members 294 8 more than 30 days ago",
      "Waiting for the committee 33 12 for more than 2 weeks, the oldest for 41 days Open the requests",
      "Waiting for the applicant 2 Asked 5 and 19 days ago",
      "Ending within 90 days 101 14 have asked to renew, 87 haven't",
    ]);
    expect(page.find(".stats-tile a").attributes("href")).toBe("/membership/requests/");
  });

  it("offers no link to the requests to someone who may not open them", async () => {
    const page = await open({ requestsUrl: "" });

    expect(page.findAll(".stats-tile a")).toEqual([]);
    expect(tiles(page)[1]).toBe("Waiting for the committee 33 12 for more than 2 weeks, the oldest for 41 days");
  });
});

describe("renewals by month", () => {
  it("says when the most memberships end, and names only the states that occur", async () => {
    const page = await open();
    const renewals = card(page, "Renewals by month");

    expect(text(renewals)).toContain(
      "97 memberships end in March and 87 in May. The committee usually decides about 13 requests a month.",
    );
    expect(renewals.find("strong").text()).toBe("97 memberships end in March and 87 in May.");
    expect(renewals.findAll(".stats-legend li").map(text)).toEqual(["Has asked to renew", "Hasn't yet"]);
    expect(text(renewals)).toContain(
      "Members can renew in the last 90 days, so later months fill up as they come closer.",
    );
    expect(renewals.find("canvas").attributes("aria-label")).toContain(
      "Jan 27: 2; Feb: 1; Mar: 97; Apr: 10; May: 87; Jun: 15; Jul: 25; Aug: 10; Sep: 3; Oct: 11; Nov: 5; Dec: 8",
    );
  });

  it("names all four states and the renewal rate once terms have run out", async () => {
    answers.renewals = renewalsInJune2027;

    const renewals = card(await open(), "Renewals by month");

    expect(renewals.findAll(".stats-legend li").map(text)).toEqual([
      "Renewed", "Ended", "Has asked to renew", "Hasn't yet",
    ]);
    expect(text(renewals)).toContain(
      "82% of the memberships that ended since March were renewed. 34 members left, and 7 May renewals still wait for the committee.",
    );
  });

  it("has the chart's figures in its table", async () => {
    const page = await open();
    const series = chartSeries(page, /Memberships that end/);

    await press(card(page, "Renewals by month"), "Show as table");

    const rows = cells(card(page, "Renewals by month"));
    expect(rows[0]).toEqual(["Month", "Memberships that end", "Renewed", "Ended", "Has asked to renew", "Hasn't yet"]);
    expect(rows[3]).toEqual(["March 2027", "97", "0", "0", "11", "86"]);
    expect(rows.at(-1)).toEqual(["Total", "274", "0", "0", "14", "260"]);
    expect(series.map(([label, data]) => [label, data[2]])).toEqual([["Has asked to renew", 11], ["Hasn't yet", 86]]);
    expect(card(page, "Renewals by month").find("canvas").exists()).toBe(false);

    await press(card(page, "Renewals by month"), "Show as chart");
    expect(card(page, "Renewals by month").find("canvas").exists()).toBe(true);
  });

  it("says so when nothing ends", async () => {
    answers.renewals = {
      ...renewalsPayload,
      months: renewalsPayload.months.map(({ month }) => ({ month, renewed: 0, ended: 0, asked: 0, not_yet: 0 })),
    } satisfies RenewalsPayload;

    const renewals = card(await open(), "Renewals by month");

    expect(text(renewals)).toBe("Renewals by month No memberships end in the next 12 months.");
  });
});

describe("members and requests over time", () => {
  it("draws members by category, joined above and left below the line", async () => {
    const page = await open();

    expect(chartSeries(page, /^Members per month, March to December 2026: Individual 201, Mirror 74, Sponsors 19 in December\.$/)
      .map(([label, data]) => [label, data.at(-1)])).toEqual([["Individual", 201], ["Mirror", 74], ["Sponsors", 19]]);
    expect(chartSeries(page, /^Joined and left per month: 109 joined and 15 left\.$/)
      .map(([label, data]) => [label, data[1]])).toEqual([["Joined", 14], ["Left", -1]]);
    expect(text(card(page, "Members"))).toContain("Without the 200 members imported in March and May.");
    // No empty band under the line: the axis ends at the most who left, three in June.
    const movement = charts.find((each) => /^Joined and left/.test(each.canvas.getAttribute("aria-label") ?? ""));
    expect(movement?.config.options?.scales?.y?.min).toBe(-3);
  });

  it("keeps the line at 0 when very few left beside the many who joined", async () => {
    answers.period = {
      ...periodPayload,
      buckets: periodPayload.buckets.map((bucket, index) => ({ ...bucket, joined: index ? 5 : 64, left: index ? 0 : 2 })),
    } satisfies PeriodPayload;
    await open();
    const movement = charts.find((each) => /^Joined and left/.test(each.canvas.getAttribute("aria-label") ?? ""));
    const y = movement!.config.options!.scales!.y!;

    // The steps Chart.js itself chooses for this axis, about 200px high: room for 12 lines of text.
    const axis = new LinearScale({ id: "y", type: "linear", ctx: null, chart: null } as never);
    Object.assign(axis, { options: { bounds: "ticks", ...y }, _range: { min: -2, max: 64 }, computeTickLimit: () => 5, _maxDigits: () => 12 });
    const steps = axis.buildTicks().map(({ value }) => value);

    expect(steps).toContain(0);
    expect(steps.filter((value) => value < 0)).toEqual([]);
  });

  it("shows the sponsors by level, stacked from Silver, with the totals of the period by dues", async () => {
    const page = await open();

    await press(card(page, "Members"), "Sponsors by level");

    const members = card(page, "Members");
    expect(chartSeries(page, /^Sponsors per month by level, March to December 2026: Silver 12, Gold 5, Ruby 1, Platinum 1 in December$/)
      .map(([label]) => label)).toEqual(["Silver", "Gold", "Ruby", "Platinum"]);
    expect(text(members)).toContain("Sponsors in total");
    expect(text(members)).toContain("Joined and left since March");
    expect(cells(members)).toEqual([
      ["Level", "Joined", "Left"],
      ["Platinum", "0", "0"],
      ["Gold", "1", "0"],
      ["Ruby", "1", "0"],
      ["Silver", "6", "1"],
      ["Total", "8", "1"],
    ]);
    // Below the table: who was imported, then what a change of level does to the figures.
    expect(text(members)).toContain(
      "Total 8 1 Without the 5 sponsors imported in March and May. "
        + "A sponsor who joins and then changes level counts once, at the new level. "
        + "Changes of level by earlier sponsors aren't counted here.",
    );
    expect(text(members)).not.toContain("members imported");

    await press(members, "Show as table");
    const rows = cells(card(page, "Members"));
    expect(rows[0]).toEqual(["Month", "Silver", "Gold", "Ruby", "Platinum", "Total"]);
    expect(rows[1]).toEqual(["March 2026", "7", "4", "0", "1", "12"]);
  });

  it("says nothing of imported sponsors when the period has none", async () => {
    answers.period = {
      ...periodPayload,
      imported: { ...periodPayload.imported, sponsors: { count: 0, months: [] } },
    } satisfies PeriodPayload;
    const page = await open();

    await press(card(page, "Members"), "Sponsors by level");

    expect(text(card(page, "Members"))).not.toContain("imported");
  });

  it.each([
    ["month", 1, "No sponsorships at the end of any month."],
    ["week", 1, "No sponsorships at the end of any week."],
    ["day", 1, "No sponsorships at the end of any day."],
    ["month", 0, "No sponsorships."],
  ] as const)("says why there is no chart of levels: per %s, %i joined and left", async (bucket, count, words) => {
    answers.period = {
      ...periodPayload,
      bucket,
      buckets: periodPayload.buckets.map((each) => ({ ...each, levels: {} })),
      sponsor_levels: periodPayload.sponsor_levels.map((level) => (
        { ...level, joined: level.code === "silver" ? count : 0, left: level.code === "silver" ? count : 0 }
      )),
    } satisfies PeriodPayload;
    const page = await open();
    const members = () => card(page, "Members");

    await press(members(), "Sponsors by level");
    expect(members().find(".col-lg-7 p").text()).toBe(words);

    await press(members(), "Show as table");
    expect(text(members())).toContain(words);
  });

  it("has a table of members and one of requests with the chart's figures", async () => {
    const page = await open();

    await press(card(page, "Members"), "Show as table");
    await press(card(page, "Requests"), "Show as table");

    const members = cells(card(page, "Members"));
    expect(members[0]).toEqual(["Month", "Individual", "Mirror", "Sponsors", "Total", "Joined", "Left"]);
    expect(members[2]).toEqual(["April 2026", "150", "60", "13", "223", "14", "1"]);
    expect(members).toHaveLength(11);
    const requests = cells(card(page, "Requests"));
    expect(requests[0]).toEqual(["Month", "Received", "Decided"]);
    expect(requests[2]).toEqual(["April 2026", "41", "27"]);
    expect(requests.at(-1)).toEqual(["Total", "165", "130"]);
  });

  it("names weeks by their first day in the tables", async () => {
    answers.period = { ...periodPayload, bucket: "week" } satisfies PeriodPayload;
    const page = await open();

    await press(card(page, "Members"), "Show as table");
    await press(card(page, "Requests"), "Show as table");

    for (const title of ["Members", "Requests"]) {
      const rows = cells(card(page, title));
      expect([rows[0][0], rows[1][0]]).toEqual(["Week", "Mar 1, 2026"]);
    }
  });

  it("gives the decision times and what became of the requests", async () => {
    const requests = card(await open(), "Requests");

    expect(text(requests)).toContain("Half are decided within 9 days");
    expect(text(requests)).toContain("9 in 10 are decided within 4 weeks");
    expect(text(requests)).toContain(
      "Without the time people took to answer a question: 21 requests waited 6 days on average for that.",
    );
    expect(text(requests)).toContain("What became of 130 requests");
    expect(requests.findAll(".stats-outcomes .stats-legend li").map(text)).toEqual([
      "Approved 111", "Rejected 9", "Ignored 6", "Withdrawn 4",
    ]);
    expect(text(requests)).not.toContain("imported");
    // What a screen reader is told about the chart.
    expect(requests.find("canvas").attributes("aria-label")).toBe(
      "Requests received and decided per month: 165 received, 130 decided.",
    );
  });

  it("gives no 9-in-10 figure from fewer than ten decisions, and no line about answers nobody gave", async () => {
    answers.period = {
      ...periodPayload,
      requests: {
        ...periodPayload.requests,
        decision_time: { count: 9, median_hours: 30, p90_hours: 50, on_hold_count: 0, on_hold_average_hours: null },
      },
    } satisfies PeriodPayload;

    const requests = card(await open(), "Requests");

    expect(text(requests)).toContain("Half are decided within 30 hours");
    expect(text(requests)).toContain("Too few decisions in this period.");
    expect(text(requests)).not.toContain("9 in 10");
    expect(text(requests)).not.toContain("Without the time");
  });

  it("says when a period has no members and no requests", async () => {
    answers.period = {
      ...periodPayload,
      buckets: periodPayload.buckets.map((bucket) => ({
        ...bucket, members: { individual: 0, mirror: 0, sponsorship: 0 }, joined: 0, left: 0, received: 0, decided: 0,
      })),
    } satisfies PeriodPayload;

    const page = await open();

    expect(text(card(page, "Members"))).toBe("Members No members in this period.");
    expect(text(card(page, "Requests"))).toBe("Requests No requests in this period.");
  });
});

describe("the period", () => {
  it("starts at twelve months and loads only the two cards again when changed", async () => {
    const page = await open();
    expect(button(page, "Last 12 months").attributes("aria-pressed")).toBe("true");
    requested = [];

    await press(page, "Last 90 days");

    expect(requested).toEqual(["/api/period?days=90"]);
    expect(window.location.search).toBe("?days=90");
    expect(button(page, "Last 90 days").attributes("aria-pressed")).toBe("true");

    await press(page, "Last 12 months");
    expect(window.location.search).toBe("");
  });

  it("keeps the old charts, faint, until the new ones are there, and lets the last choice win", async () => {
    const page = await open();
    const waiting: Record<string, (payload: PeriodPayload) => void> = {};
    answers.period = (query) => new Promise<PeriodPayload>((resolve) => (waiting[query] = resolve));

    await press(page, "Last 90 days");

    expect(card(page, "Members").find(".stats-stale canvas").exists()).toBe(true);
    expect(card(page, "Requests").find(".stats-stale canvas").exists()).toBe(true);
    expect(page.findAll(".stats-stale")).toHaveLength(2);

    await press(page, "Since the start");
    const answer = (received: number): PeriodPayload => ({
      ...periodPayload,
      buckets: periodPayload.buckets.map((bucket) => ({ ...bucket, received })),
    });
    waiting["days=all"](answer(2));
    await flushPromises();
    waiting["days=90"](answer(5));
    await flushPromises();

    expect(chartSeries(page, /^Requests received and decided/)[0][1][0]).toBe(2);
    expect(page.findAll(".stats-stale")).toHaveLength(0);
  });

  it("keeps the table shown when the period changes", async () => {
    const page = await open();
    await press(card(page, "Requests"), "Show as table");

    await press(page, "Since the start");

    expect(cells(card(page, "Requests"))[0]).toEqual(["Month", "Received", "Decided"]);
  });

  it("takes the period from the address and returns to it with Back", async () => {
    window.history.replaceState(null, "", "/membership/stats/?days=all");
    const page = await open();
    expect(requested).toContain("/api/period?days=all");
    expect(button(page, "Since the start").attributes("aria-pressed")).toBe("true");

    window.history.replaceState(null, "", "/membership/stats/?from=2026-11-02&to=2026-12-31");
    requested = [];
    window.dispatchEvent(new PopStateEvent("popstate"));
    await flushPromises();

    expect(requested).toEqual(["/api/period?from=2026-11-02&to=2026-12-31"]);
    expect(button(page, "Nov 2 to Dec 31, 2026").attributes("aria-pressed")).toBe("true");
  });

  it.each(["?days=30", "?days=180", "?from=2026-12-31&to=2026-01-01", "?days=junk"])(
    "shows twelve months for %s and tidies the address",
    async (search) => {
      window.history.replaceState(null, "", `/membership/stats/${search}`);

      await open();

      expect(requested).toContain("/api/period");
      expect(window.location.search).toBe("");
    },
  );

  it("falls back to twelve months when the server refuses the dates in the address", async () => {
    window.history.replaceState(null, "", "/membership/stats/?from=2030-01-01&to=2030-02-01");
    answers.period = (query) => (query ? 400 : periodPayload);

    const page = await open();

    expect(window.location.search).toBe("");
    expect(button(page, "Last 12 months").attributes("aria-pressed")).toBe("true");
    expect(card(page, "Members").find("canvas").exists()).toBe(true);
  });

  it("opens the picker on the shown period and applies the dates chosen in it", async () => {
    const page = await open();

    await press(page, "Custom");

    const inputs = page.findAll<HTMLInputElement>(".date-range-picker input");
    expect(inputs.map((input) => input.element.value)).toEqual(["Mar 1, 2026", "Dec 31, 2026"]);
    await inputs[0].setValue("Nov 2, 2026");
    requested = [];
    await page.find(".date-range-picker form").trigger("submit");
    await flushPromises();

    expect(requested).toEqual(["/api/period?from=2026-11-02&to=2026-12-31"]);
    expect(window.location.search).toBe("?from=2026-11-02&to=2026-12-31");
    expect(page.find(".date-range-picker").exists()).toBe(false);
    await press(page, "Nov 2 to Dec 31, 2026");
    expect(page.find(".date-range-picker").exists()).toBe(true);
  });

  it("closes the picker on Back and shows the address's period, with the focus on Custom", async () => {
    const page = await open();
    await press(page, "Last 90 days");
    await press(page, "Custom");
    expect(document.activeElement?.closest(".date-range-picker")).not.toBeNull();

    window.history.replaceState(null, "", "/membership/stats/");
    window.dispatchEvent(new PopStateEvent("popstate"));
    await flushPromises();

    expect(page.find(".date-range-picker").exists()).toBe(false);
    expect(button(page, "Last 12 months").attributes("aria-pressed")).toBe("true");
    expect(button(page, "Custom").attributes("aria-pressed")).toBe("false");
    expect(document.activeElement).toBe(button(page, "Custom").element);
  });

  it("takes dates in the picker while the renewals, which carry today, are still loading", async () => {
    const fetched = globalThis.fetch;
    vi.stubGlobal("fetch", (url: string) => (url === "/api/renewals" ? new Promise(() => {}) : fetched(url)));
    const page = await open();

    await press(page, "Custom");
    const inputs = page.findAll<HTMLInputElement>(".date-range-picker input");
    expect(inputs.map((input) => input.element.value)).toEqual(["Mar 1, 2026", "Dec 31, 2026"]);
    await inputs[0].setValue("Nov 2, 2026");
    requested = [];
    await page.find(".date-range-picker form").trigger("submit");
    await flushPromises();

    expect(requested).toEqual(["/api/period?from=2026-11-02&to=2026-12-31"]);
    expect(card(page, "Renewals by month").find("[role=status]").text()).toBe("Loading...");
  });

  it("still opens the picker when the renewals, which carry today, could not be loaded", async () => {
    answers.renewals = 500;
    const page = await open();

    await press(page, "Custom");

    expect(page.findAll<HTMLInputElement>(".date-range-picker input").map((input) => input.element.value))
      .toEqual(["Mar 1, 2026", "Dec 31, 2026"]);
  });
});

describe("loading and failing", () => {
  it("says that each card is loading", () => {
    vi.stubGlobal("fetch", () => new Promise(() => {}));
    const page = mount(MembershipStatsPage, { props: { bootstrap: BOOTSTRAP } });

    for (const title of ["Renewals by month", "Members", "Requests", "From account to member", "Country of residence", "Sponsorships"]) {
      expect(card(page, title).find("[role=status]").text()).toBe("Loading...");
    }
    expect(page.findAll(".stats-tile")).toHaveLength(4);
  });

  it.each([
    ["today", ["sponsorships"]],
    ["renewals", ["renewals"]],
    ["period", ["members", "requests"]],
    ["accounts", ["accounts", "countries"]],
  ] as const)("keeps the other cards when the %s API fails, and tries again", async (name, nouns) => {
    const good = answers[name];
    answers[name] = 503;
    const page = await open();

    const alerts = page.findAll("[role=alert]").map(text);
    const expected = nouns.map((noun) => `Unable to load the ${noun} right now. Try again`);
    if (name === "today") {
      expected.unshift("Unable to load the members right now. Try again");
    }
    expect(alerts).toEqual(expected);

    answers[name] = good as never;
    requested = [];
    await press(page.find("[role=alert]"), "Try again");

    expect(requested).toEqual([`/api/${name}`]);
    expect(page.findAll("[role=alert]")).toEqual([]);
  });
});

describe("who and where", () => {
  it("shows the steps from account to member and who could apply", async () => {
    const funnel = card(await open(), "From account to member");

    expect(funnel.findAll(".stats-step").map(text)).toEqual([
      "Accounts 4,357",
      "Signed the Code of Conduct 1,240",
      "Gave their country 860",
      "Did both, so can apply 612",
      "Individual members 201",
    ]);
    expect(text(funnel)).toContain("411 people could apply today and haven't.");
  });

  it.each([
    [1, "1 person could apply today and hasn't."],
    [0, ""],
  ])("words %i who could apply", async (could_apply, sentence) => {
    answers.accounts = { ...accountsPayload, could_apply } satisfies AccountsPayload;

    const funnel = card(await open(), "From account to member");

    expect(funnel.find(".stats-could-apply").exists() ? text(funnel.find(".stats-could-apply")) : "").toBe(sentence);
  });

  it("has the steps as a table", async () => {
    const page = await open();

    await press(card(page, "From account to member"), "Show as table");

    const rows = cells(card(page, "From account to member"));
    expect(rows[0]).toEqual(["Step", "People", "Share of accounts"]);
    expect(rows[1]).toEqual(["Accounts", "4,357", "100%"]);
    expect(rows[3]).toEqual(["Gave their country", "860", "20%"]);
  });

  it("ranks eight countries, shows the rest on request, and counts those without one", async () => {
    const page = await open();
    const countries = () => card(page, "Country of residence");

    expect(countries().findAll(".stats-country").map(text)).toEqual([
      "United States 57", "United Kingdom 18", "Japan 12", "Switzerland 10",
      "India 9", "Germany 8", "Netherlands 7", "Canada 6",
    ]);
    expect(text(countries())).toContain("13 members haven't given one.");

    await press(countries(), "Show 33 more countries");
    expect(countries().findAll(".stats-country")).toHaveLength(41);
    await press(countries(), "Show fewer");
    expect(countries().findAll(".stats-country")).toHaveLength(8);

    await press(countries(), "All accounts");
    expect(text(countries().findAll(".stats-country")[0])).toBe("United States 729");
    expect(text(countries())).toContain("3,497 accounts haven't given one.");
  });

  it("says that no people are members when the list of them is empty", async () => {
    // Organizations may be members all the same: the list is of people and their countries.
    const none = { total: 0, without_country: 0, countries: [] };
    answers.accounts = {
      ...accountsPayload,
      countries: { members: none, accounts: none },
    } satisfies AccountsPayload;
    const page = await open();
    const countries = card(page, "Country of residence");

    expect(text(countries)).toContain("No people are members.");
    await press(countries, "All accounts");
    expect(text(card(page, "Country of residence"))).toContain("No accounts.");
  });

  it("says one more country in the singular", async () => {
    const { members } = accountsPayload.countries;
    answers.accounts = {
      ...accountsPayload,
      countries: { ...accountsPayload.countries, members: { ...members, countries: members.countries.slice(0, 9) } },
    } satisfies AccountsPayload;

    const countries = card(await open(), "Country of residence");

    expect(button(countries, "Show 1 more country").exists()).toBe(true);
  });

  it("lists the sponsorships by dues with the total and the reduced ones", async () => {
    const sponsorships = card(await open(), "Sponsorships");

    expect(cells(sponsorships)).toEqual([
      ["Level", "Sponsors", "Dues a year", "Ending within 90 days"],
      ["Platinum", "1", "$100,000", "-"],
      ["Gold", "5", "$85,000", "1, $5,000"],
      ["Ruby", "1", "$5,000", "-"],
      ["Silver", "12", "$30,000", "2, $5,000"],
      ["Total", "19", "$220,000", "3, $10,000"],
    ]);
    expect(text(sponsorships)).toContain("1 sponsor pays less than the full price, $15,000 less a year in total.");
  });

  it("says nothing about reduced dues when every sponsor pays in full", async () => {
    answers.today = {
      ...todayPayload,
      sponsorships: { ...todayPayload.sponsorships, reduced_count: 0, reduced_by_usd: 0 },
    } satisfies TodayPayload;

    const sponsorships = card(await open(), "Sponsorships");

    expect(cells(sponsorships)).toHaveLength(6);
    expect(text(sponsorships)).not.toContain("full price");
  });

  it("says when there are no sponsors", async () => {
    answers.today = {
      ...todayPayload,
      sponsorships: { levels: [], reduced_count: 0, reduced_by_usd: 0 },
    } satisfies TodayPayload;

    const sponsorships = card(await open(), "Sponsorships");

    expect(text(sponsorships)).toBe("Sponsorships No sponsorships.");
  });
});

describe("tips", () => {
  async function point(target: DOMWrapper<Element>): Promise<void> {
    await target.trigger("pointerenter", { pointerType: "mouse" });
  }

  it("gives a country's share of the list shown", async () => {
    const page = await open();
    const rows = () => card(page, "Country of residence").findAll(".stats-tip-target");

    await point(rows()[1]);
    expect(openTip(page)).toBe("United Kingdom / 18 of 201 members, 9%");
    await rows()[1].trigger("pointerleave", { pointerType: "mouse" });
    expect(openTip(page)).toBe("");

    await press(card(page, "Country of residence"), "All accounts");
    await rows()[1].trigger("click");
    expect(openTip(page)).toBe("United Kingdom / 18 of 4,357 accounts, less than 1%");
  });

  it("compares each step with all accounts and with the step before it", async () => {
    // More gave a country than signed, and nobody did both: over 100%, and nothing to compare with.
    answers.accounts = {
      ...accountsPayload,
      steps: { accounts: 4357, signed_coc: 800, gave_country: 1000, both: 0, individual_members: 3 },
    } satisfies AccountsPayload;
    const page = await open();
    const names = card(page, "From account to member").findAll(".stats-tip-focus").map((step) => step.attributes("aria-label"));

    expect(names).toEqual([
      "Accounts: 4,357 of 4,357 accounts, 100%",
      "Signed the Code of Conduct: 800 of 4,357 accounts, 18%",
      "Gave their country: 1,000 of 4,357 accounts, 23%, 125% of the bar above (800)",
      "Did both, so can apply: 0 of 4,357 accounts, 0%, 0% of the bar above (1,000)",
      "Individual members: 3 of 4,357 accounts, less than 1%",
    ]);
  });

  it("opens one tip at a time and closes it with Escape or a press elsewhere", async () => {
    const page = await open();
    const steps = card(page, "From account to member").findAll(".stats-tip-target");
    const outcomes = card(page, "Requests").findAll(".stats-tip-target");

    await steps[2].trigger("click");
    expect(openTip(page)).toBe("Gave their country / 860 of 4,357 accounts, 20% / 69% of the bar above (1,240)");
    await outcomes[0].trigger("click");
    expect(openTip(page)).toBe("Approved / 111 of 130 requests, 85%");

    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    await flushPromises();
    expect(openTip(page)).toBe("");

    await outcomes[0].trigger("click");
    document.body.dispatchEvent(new Event("pointerdown", { bubbles: true }));
    await flushPromises();
    expect(openTip(page)).toBe("");
  });

  it("opens on keyboard focus without making a row something a click focuses", async () => {
    const page = await open();
    const row = card(page, "Country of residence").findAll(".stats-tip-target")[0];
    const focusable = row.find("[tabindex='0']");

    expect(row.attributes("tabindex")).toBeUndefined();
    expect(focusable.attributes("aria-label")).toBe("United States: 57 of 201 members, 28%");
    await focusable.trigger("focus");
    expect(openTip(page)).toBe("United States / 57 of 201 members, 28%");
  });

  it.each([
    ["Renewals by month", 0, 2, "March 2027 / 97 memberships end / Has asked to renew: 11, 11% / Hasn't yet: 86, 89%"],
    ["Members", 0, 5, "End of August 2026 / Individual: 196, 69% / Mirror: 71, 25% / Sponsors: 17, 6% / Total: 284"],
    ["Members", 1, 4, "July 2026 / Joined: 22 of 109, 20% / Left: 2 of 15, 13%"],
    ["Requests", 0, 1, "April 2026 / Received: 41 of 165, 25% / Decided: 27 of 130, 21%"],
  ])("shows the column of %s under the pointer (chart %i)", async (title, chart, column, tip) => {
    const page = await open();

    await point(card(page, title).findAll(".stats-chart")[chart].findAll(".stats-hit")[column]);

    expect(openTip(page)).toBe(tip);
  });

  it("gives no share of nobody", async () => {
    answers.period = {
      ...periodPayload,
      buckets: periodPayload.buckets.map((bucket) => ({ ...bucket, left: 0 })),
    } satisfies PeriodPayload;
    const page = await open();

    await point(card(page, "Members").findAll(".stats-chart")[1].findAll(".stats-hit")[4]);

    expect(openTip(page)).toBe("July 2026 / Joined: 22 of 109, 20% / Left: 0");
  });

  it("gives each level's share of the sponsors", async () => {
    const page = await open();
    await press(card(page, "Members"), "Sponsors by level");

    await point(card(page, "Members").findAll(".stats-hit")[9]);

    expect(openTip(page)).toBe(
      "End of December 2026 / Silver: 12, 63% / Gold: 5, 26% / Ruby: 1, 5% / Platinum: 1, 5% / Total: 19",
    );
  });

  it("walks a chart's columns with the arrow keys", async () => {
    const page = await open();
    const keys = card(page, "Requests").find(".stats-chart-keys");

    await keys.trigger("focus");
    expect(openTip(page)).toBe("March 2026 / Received: 20 of 165, 12% / Decided: 12 of 130, 9%");
    await keys.trigger("keydown", { key: "ArrowRight" });
    expect(openTip(page)).toBe("April 2026 / Received: 41 of 165, 25% / Decided: 27 of 130, 21%");
    expect(keys.attributes("aria-valuetext")).toBe("April 2026: Received: 41 of 165, 25%, Decided: 27 of 130, 21%");
    await keys.trigger("keydown", { key: "End" });
    expect(openTip(page)).toBe("December 2026 / Received: 17 of 165, 10% / Decided: 7 of 130, 5%");
    await keys.trigger("keydown", { key: "ArrowRight" });
    expect(openTip(page)).toBe("December 2026 / Received: 17 of 165, 10% / Decided: 7 of 130, 5%");
    await keys.trigger("keydown", { key: "Home" });
    expect(openTip(page)).toBe("March 2026 / Received: 20 of 165, 12% / Decided: 12 of 130, 9%");
    await keys.trigger("blur");
    expect(openTip(page)).toBe("");
  });
});
