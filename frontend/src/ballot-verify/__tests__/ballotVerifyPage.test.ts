import { enableAutoUnmount, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import BallotVerifyPage from "../BallotVerifyPage.vue";
import type { BallotVerifyBootstrap, BallotVerifyResponse } from "../types";

function flushPromises(): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, 0);
  });
}

const bootstrap: BallotVerifyBootstrap = {
  apiUrl: "/api/v1/elections/ballot/verify",
  verifyBallotHashUrl: "/static/verify-ballot-hash.py",
  verifyBallotChainUrl: "/static/verify-ballot-chain.py",
  verifyAuditLogUrl: "/static/verify-audit-log.py",
  auditLogUrlTemplate: "/elections/__election_id__/audit/",
  publicBallotsUrlTemplate: "/elections/__election_id__/public/ballots.json",
};

const foundBallot: BallotVerifyResponse = {
  is_valid_receipt: true,
  found: true,
  election: { id: 1, name: "Board election" },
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
  // Mounted pages listen to popstate on window, so a leftover one would answer other tests' navigation.
  enableAutoUnmount(afterEach);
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
    expect(wrapper.text()).toContain("included in the final tally");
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

  it("links no public verification pages while the election is still open", async () => {
    // The ballots ledger and the audit log only exist (non-404) once voting has ended.
    stubApi({ ...foundBallot, election_status: "open" });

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

  it("restores the receipt from the URL and reloads on back/forward", async () => {
    const receipt = "a".repeat(64);
    const fetchMock = stubApi(foundBallot);
    const wrapper = mount(BallotVerifyPage, { props: { bootstrap } });
    await flushPromises();
    expect(fetchMock).not.toHaveBeenCalled();

    window.history.replaceState(null, "", `/elections/ballot/verify/?receipt=${receipt}`);
    window.dispatchEvent(new PopStateEvent("popstate"));
    await flushPromises();

    expect((wrapper.get("#id_receipt").element as HTMLInputElement).value).toBe(receipt);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(String((fetchMock.mock.calls[0] as unknown[])[0])).toContain(`receipt=${receipt}`);
    expect(wrapper.text()).toContain("Ballot status");
  });

  it("removes the popstate listener on unmount", () => {
    const addEventListener = vi.spyOn(window, "addEventListener");
    const removeEventListener = vi.spyOn(window, "removeEventListener");

    const wrapper = mount(BallotVerifyPage, {
      props: { bootstrap },
    });

    const popstateListener = addEventListener.mock.calls.find(([eventName]) => eventName === "popstate")?.[1];
    expect(popstateListener).toEqual(expect.any(Function));

    wrapper.unmount();

    expect(removeEventListener).toHaveBeenCalledWith("popstate", popstateListener);
  });
});
