import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import BallotVerifyPage from "../BallotVerifyPage.vue";
import type { BallotVerifyBootstrap, BallotVerifyResponse } from "../types";

const bootstrap: BallotVerifyBootstrap = {
  apiUrl: "/api/v1/elections/ballot/verify",
  csrfToken: "csrf-from-page",
  verifyBallotHashUrl: "/static/verify-ballot-hash.py",
  verifyBallotChainUrl: "/static/verify-ballot-chain.py",
  verifyAuditLogUrl: "/static/verify-audit-log.py",
  algorithmUrl: "/elections/algorithm/",
  auditLogUrlTemplate: "/elections/__election_id__/audit/",
  publicBallotsUrlTemplate: "/elections/__election_id__/public/ballots.json",
};

const foundBallot: BallotVerifyResponse = {
  is_valid_receipt: true,
  found: true,
  election: { id: 1, name: "Board election", algorithm_version: "1.0" },
  election_status: "tallied",
  submitted_date: "2026-04-10",
  is_superseded: false,
  candidates: [],
};

function stubApi(body: object, status = 200): ReturnType<typeof vi.fn> {
  const fetchMock = vi.fn(async () => new Response(JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

async function verify(receipt: string) {
  const wrapper = mount(BallotVerifyPage, {
    props: { bootstrap },
  });

  await wrapper.get("#id_receipt").setValue(receipt);
  await wrapper.get("form").trigger("submit");
  await flushPromises();
  await flushPromises();
  return wrapper;
}

describe("BallotVerifyPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    window.history.replaceState(null, "", "/elections/ballot/verify/");
  });

  it("submits a receipt lookup and renders tallied verification details", async () => {
    stubApi({
      ...foundBallot,
      candidates: [
        { id: 7, username: "alice" },
        { id: 3, username: "Bob" },
      ],
    });

    const wrapper = await verify("a".repeat(64));

    expect(wrapper.get('button[type="submit"]').attributes("title")).toBe(
      "Check this ballot receipt code in the ballot ledger",
    );
    expect(wrapper.text()).toContain("Board election");
    expect(wrapper.text()).toContain(
      "Enter the 64-character ballot receipt code you received after submitting your ballot. This page confirms whether a ballot with that code is recorded. It does not show your selections, your identity, or exact timestamps.",
    );
    expect(wrapper.text()).toContain("Yes: a ballot with this receipt code is recorded for this election.");
    expect(wrapper.text()).toContain("Submission date: Apr 10, 2026");
    expect(wrapper.text()).toContain("The server reports this ballot as counted in the final tally");
    expect(wrapper.find('a[href="/elections/1/public/ballots.json"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/elections/1/"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/elections/1/audit/"]').exists()).toBe(true);
    expect(wrapper.get("pre code").text()).toBe(
      [
        "# Copy/paste these values into verify-ballot-hash.py",
        "election_id = 1",
        "# Locate your voting credential in the first email you received, titled 'Your voting credential for Board election'.",
        "candidate_ids_by_username = {",
        '    "alice": 7,',
        '    "Bob": 3,',
        "}",
      ].join("\n"),
    );
  });

  it("links the rules page of the ballot's election by version, and the current rules before any lookup", async () => {
    stubApi(foundBallot);

    const wrapper = await verify("a".repeat(64));

    expect(wrapper.find('a[href="/elections/algorithm/1.0/"]').text()).toBe("version 1.0");
    expect(wrapper.find('a[href="/elections/algorithm/"]').exists()).toBe(true);
    expect(wrapper.text()).not.toContain("80-digit");
  });

  it("does not say whether a ballot was replaced while the election is open", async () => {
    stubApi({ ...foundBallot, election_status: "open", is_superseded: null });

    const wrapper = await verify("e".repeat(64));

    expect(wrapper.text()).toContain("We will not report whether any ballot is included in the final tally");
    expect(wrapper.text()).not.toContain("Ballot status:");
    expect(wrapper.text()).not.toContain("Superseded");
    expect(wrapper.text()).not.toContain("replaced by a later submission");
  });

  it("links no public verification pages while the election is still open", async () => {
    // The ballots ledger and the audit log only exist (non-404) once voting has ended.
    stubApi({ ...foundBallot, election_status: "open", is_superseded: null });

    const wrapper = await verify("d".repeat(64));

    expect(wrapper.text()).toContain("still open");
    expect(wrapper.text()).not.toContain("Public verification");
    expect(wrapper.find('a[href="/elections/1/public/ballots.json"]').exists()).toBe(false);
    expect(wrapper.find('a[href="/elections/1/audit/"]').exists()).toBe(false);
  });

  it("renders public verification links for closed elections", async () => {
    stubApi({ ...foundBallot, election_status: "closed" });

    const wrapper = await verify("b".repeat(64));

    expect(wrapper.text()).toContain("recorded and locked");
    expect(wrapper.text()).toContain("Yes: a ballot with this receipt code is recorded for this election.");
    expect(wrapper.text()).toContain("Public verification");
    expect(wrapper.find('a[href="/elections/1/public/ballots.json"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/elections/1/audit/"]').exists()).toBe(true);
  });

  it.each([
    ["closed", "will not be included in the upcoming tally"],
    ["tallied", "was not included in the final tally"],
  ])("says that a replaced ballot does not count once the election is %s", async (status, sentence) => {
    stubApi({ ...foundBallot, election_status: status, is_superseded: true });

    const wrapper = await verify("a".repeat(64));

    expect(wrapper.text()).toContain(sentence);
    expect(wrapper.text()).toContain("Ballot status: Superseded (replaced by a later submission)");
    expect(wrapper.text()).not.toContain("Final ballot submission");
  });

  const UNCOUNTED = "This ballot is recorded. The votes haven't been counted yet.";

  it.each([
    ["counted", "tallied", false, "alert-success", "This ballot was counted."],
    ["replaced", "tallied", true, "alert-warning", "This ballot was not counted. A later one replaced it."],
    ["open", "open", null, "alert-info", UNCOUNTED],
    ["closed", "closed", false, "alert-info", UNCOUNTED],
    ["closed, replaced", "closed", true, "alert-info", UNCOUNTED],
  ])("says what matters about a %s ballot in a coloured box above the details", async (_label, status, replaced, colour, headline) => {
    stubApi({ ...foundBallot, election_status: status, is_superseded: replaced });

    const wrapper = await verify("a".repeat(64));

    const answer = wrapper.get("[data-ballot-answer]");
    expect(answer.classes()).toContain(colour);
    expect(answer.get("strong").text()).toBe(headline);
    expect(answer.text()).toContain("It was recorded on Apr 10, 2026 for Board election.");
    // The box of an uncounted ballot reads the same whether or not a later one replaced it.
    if (headline === UNCOUNTED) {
      expect(answer.text()).toBe(`${UNCOUNTED} It was recorded on Apr 10, 2026 for Board election.`);
    }
  });

  it("tells what to do about a replaced ballot, and what a counted answer cannot prove", async () => {
    stubApi({ ...foundBallot, is_superseded: true });
    const replaced = await verify("a".repeat(64));
    expect(replaced.get("[data-ballot-answer]").text()).toContain(
      "The same voter voted again before the close, and only the latest ballot counts. Check the code from your newest receipt email.",
    );

    stubApi(foundBallot);
    const counted = await verify("a".repeat(64));
    expect(counted.get("[data-ballot-answer]").text()).toContain(
      "The server reports this ballot as counted in the final tally. This page cannot prove that: to check the stored ranking and weight yourself, run verify-ballot-chain.py with your own ranking.",
    );
  });

  it("puts the field first, then the answer, with everything else closed under two headings", async () => {
    stubApi(foundBallot);

    const wrapper = await verify("a".repeat(64));

    const order = wrapper.findAll("form, [data-ballot-answer], details > summary");
    expect(order.map((part) => (part.element.tagName === "SUMMARY" ? part.text() : part.element.tagName))).toEqual([
      "FORM",
      "DIV",
      "Details and public ledger",
      "Check the count yourself (scripts)",
    ]);
    expect(wrapper.findAll("details").every((section) => !(section.element as HTMLDetailsElement).open)).toBe(true);
    const [details, scripts] = wrapper.findAll("details").map((section) => section.text());
    for (const text of [
      "Yes: a ballot with this receipt code is recorded for this election.",
      "Election status: tallied",
      "Submission date: Apr 10, 2026",
      "Ballot status: Final ballot submission",
      "Public ballots ledger (JSON)",
      "Audit log",
      "Copy/paste constants for local verification",
      "It includes the election ID, candidate username-to-ID mapping, and where to find your voting credential.",
      "set election_id to the same value and enter your own ranking and the weight from your receipt email.",
    ]) {
      expect(details).toContain(text);
    }
    for (const text of [
      "It does not show your selections, your identity, or exact timestamps.",
      "After the election closes, we will publish an anonymized ballots ledger and a public audit log",
      "your receipt details produce the receipt code you were given. It says nothing about what the server stored.",
      "Only this script checks the stored ranking.",
      "the published audit log matches what was recorded in Rekor under Astra's key.",
    ]) {
      expect(scripts).toContain(text);
    }
  });

  it("offers the scripts and their explanation before any lookup", async () => {
    const wrapper = mount(BallotVerifyPage, { props: { bootstrap } });

    expect(wrapper.findAll("summary").map((summary) => summary.text())).toEqual(["Check the count yourself (scripts)"]);
    expect(wrapper.find('a[href="/static/verify-ballot-chain.py"]').exists()).toBe(true);
    expect(wrapper.text()).toContain("The 64 characters from your receipt email.");
  });

  it("says that a malformed receipt code is not one, rather than that no ballot has it", async () => {
    stubApi({
      ...foundBallot, is_valid_receipt: false, found: false, election: null,
      election_status: "", submitted_date: "", is_superseded: false,
    });

    const wrapper = await verify("abc");

    expect(wrapper.get(".alert-danger").text()).toContain("Invalid ballot receipt code.");
    expect(wrapper.text()).not.toContain("No ballot has this receipt code.");
  });

  it("says what to check when no ballot has the code", async () => {
    stubApi({ ...foundBallot, found: false, election: null, election_status: "", submitted_date: "" });

    const wrapper = await verify("c".repeat(64));

    const answer = wrapper.get("[data-ballot-answer]");
    expect(answer.classes()).toContain("alert-danger");
    expect(answer.get("strong").text()).toBe("No ballot has this receipt code.");
    expect(answer.text()).toContain("Check that you copied all 64 characters, or use the code from your newest receipt email.");
    expect(wrapper.text()).not.toContain("Details and public ledger");
  });

  it("shows the API's reason when verification is rate limited", async () => {
    stubApi({ ok: false, error: "Too many verification requests. Please wait a moment and try again." }, 429);

    const wrapper = await verify("e".repeat(64));

    expect(wrapper.get(".alert-danger").text()).toBe("Too many verification requests. Please wait a moment and try again.");
    expect(wrapper.find("[data-ballot-answer]").exists()).toBe(false);
  });

  it("clears the result without asking the API when the receipt is emptied", async () => {
    const fetchMock = stubApi(foundBallot);

    const wrapper = await verify("");

    expect(fetchMock).not.toHaveBeenCalled();
    expect(wrapper.text()).not.toContain("Ballot status");
    expect(wrapper.find(".alert-danger").exists()).toBe(false);
  });

  it("posts the receipt in the body with the bootstrap CSRF token, never in the URL", async () => {
    const receipt = "a".repeat(64);
    const fetchMock = stubApi(foundBallot);

    await verify(receipt);

    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe(bootstrap.apiUrl);
    expect(init.method).toBe("POST");
    expect(JSON.parse(String(init.body))).toEqual({ receipt });
    expect((init.headers as Record<string, string>)["X-CSRFToken"]).toBe("csrf-from-page");
    expect(window.location.search).toBe("");
    expect(window.location.hash).toBe("");
  });

  it.each([
    ["the fragment of an emailed link", "#receipt="],
    ["the query string of a link emailed before receipts moved to the fragment", "?receipt="],
  ])("looks up the receipt in %s and removes it from the address bar", async (_label, prefix) => {
    const receipt = "a".repeat(64);
    window.history.replaceState(null, "", `/elections/ballot/verify/${prefix}${receipt}`);
    const fetchMock = stubApi(foundBallot);

    const wrapper = mount(BallotVerifyPage, { props: { bootstrap } });
    await flushPromises();

    expect(window.location.pathname + window.location.search + window.location.hash).toBe("/elections/ballot/verify/");
    expect((wrapper.get("#id_receipt").element as HTMLInputElement).value).toBe(receipt);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(String((fetchMock.mock.calls[0] as unknown[])[0])).not.toContain(receipt);
    expect(wrapper.text()).toContain("Ballot status");
  });
});
