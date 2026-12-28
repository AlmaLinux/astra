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

  it("says that a malformed receipt code is not one, rather than that no ballot has it", async () => {
    stubApi({
      ...foundBallot, is_valid_receipt: false, found: false, election: null,
      election_status: "", submitted_date: "", is_superseded: false,
    });

    const wrapper = await verify("abc");

    expect(wrapper.get(".alert-danger").text()).toContain("Invalid ballot receipt code.");
    expect(wrapper.text()).not.toContain("No ballot with this receipt code was found.");
  });

  it("renders the tightened missing-receipt warning", async () => {
    stubApi({ ...foundBallot, found: false, election: null, election_status: "", submitted_date: "" });

    const wrapper = await verify("c".repeat(64));

    expect(wrapper.text()).toContain("No ballot with this receipt code was found.");
    expect(wrapper.text()).not.toContain("No ballot with this ballot receipt code was found.");
  });

  it("shows the API's reason when verification is rate limited", async () => {
    stubApi({ ok: false, error: "Too many verification requests. Please wait a moment and try again." }, 429);

    const wrapper = await verify("e".repeat(64));

    expect(wrapper.get(".alert-danger").text()).toBe("Too many verification requests. Please wait a moment and try again.");
    expect(wrapper.text()).not.toContain("No ballot with this receipt code was found.");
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
