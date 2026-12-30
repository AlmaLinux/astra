import { mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import ElectionActionCard from "../ElectionActionCard.vue";
import type { ElectionDetailBootstrap, ElectionInfoPayload, ElectionManageUrls } from "../types";

const manage: ElectionManageUrls = {
  extendApiUrl: "/api/v1/elections/1/extend-end",
  concludeApiUrl: "/api/v1/elections/1/conclude",
  autoEndApiUrl: "/api/v1/elections/1/auto-end",
  tallyApiUrl: "/api/v1/elections/1/tally",
  startApiUrl: "/api/v1/elections/1/start",
  startPreviewApiUrl: "/api/v1/elections/1/start-preview",
  startProgressApiUrl: "/api/v1/elections/1/mail-progress?kind=start",
  autoStartApiUrl: "/api/v1/elections/1/auto-start",
};

const bootstrap: ElectionDetailBootstrap = {
  infoApiUrl: "/api/v1/elections/1/info",
  candidatesApiUrl: "/api/v1/elections/1/candidates",
  voteUrl: "/elections/1/vote/",
  membershipRequestUrl: "/membership/request/",
  auditLogUrl: "/elections/1/audit/",
  publicBallotsUrl: "/elections/1/public/ballots.json",
  publicAuditUrl: "/elections/1/public/audit.json",
  manage: null,
};

function electionPayload(overrides: Partial<ElectionInfoPayload> = {}): ElectionInfoPayload {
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
    voted_at: null,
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

describe("ElectionActionCard", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders the open voter state with email hint and issued timestamp", () => {
    const election = electionPayload({
      can_vote: true,
      credential_sent_to: "viewer@example.com",
      // A non-UTC offset must be converted, not dropped, before printing "UTC".
      credential_issued_at: "2026-04-01T14:30:00+02:00",
    });
    const wrapper = mount(ElectionActionCard, { props: { bootstrap, election } });

    expect(wrapper.text()).toContain("Vote");
    expect(wrapper.text()).toContain("You'll need your voting credential, which was sent to viewer@example.com.");
    expect(wrapper.text()).toContain("Voting credential issued: Apr 1, 2026, 12:30 UTC");
  });

  it("names no address when none is known to have received the credential", () => {
    const wrapper = mount(ElectionActionCard, { props: { bootstrap, election: electionPayload({ can_vote: true }) } });

    expect(wrapper.text()).toContain("You'll need your voting credential.");
    expect(wrapper.text()).not.toContain("sent to");
  });

  it("tells a voter who has voted when, and offers to change the vote", () => {
    const election = electionPayload({
      can_vote: true,
      voted_at: "2026-12-29T19:41:00+00:00",
      credential_sent_to: "viewer@example.com",
    });
    const wrapper = mount(ElectionActionCard, { props: { bootstrap, election } });

    expect(wrapper.text()).toContain(
      "You voted on Dec 29, 2026, 19:41 UTC. You can change your vote until voting closes. Only the latest ballot counts.",
    );
    expect(wrapper.get('a[href="/elections/1/vote/"]').text()).toBe("Change your vote");
    // Changing it takes the credential again.
    expect(wrapper.text()).toContain("sent to viewer@example.com");
  });

  it.each([
    ["has not voted", { can_vote: true }],
    ["can no longer vote", { status: "closed", election_is_finished: true }],
  ])("says nothing about a vote to someone who %s", (_case, overrides) => {
    const wrapper = mount(ElectionActionCard, { props: { bootstrap, election: electionPayload(overrides) } });

    expect(wrapper.text()).not.toContain("You voted");
    expect(wrapper.text()).not.toContain("Change your vote");
  });

  it("renders the open ineligible state with membership request link", () => {
    const wrapper = mount(ElectionActionCard, { props: { bootstrap, election: electionPayload() } });

    expect(wrapper.text()).toContain("You're not eligible to vote in this election.");
    expect(wrapper.text()).toContain("Request membership");
    expect(wrapper.find('a[href="/membership/request/"]').exists()).toBe(true);
  });

  it("renders the finished state with the artifact URLs", () => {
    const wrapper = mount(ElectionActionCard, {
      props: { bootstrap, election: electionPayload({ status: "closed", election_is_finished: true }) },
    });

    expect(wrapper.find('a[href="/elections/1/audit/"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/elections/1/public/ballots.json"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/elections/1/public/audit.json"]').exists()).toBe(true);
  });

  it("shows no manager actions without the manager URLs", () => {
    const wrapper = mount(ElectionActionCard, { props: { bootstrap, election: electionPayload() } });

    expect(wrapper.text()).not.toContain("Extend Election");
    expect(wrapper.text()).not.toContain("Conclude Election");
  });

  // The actions follow the status the API reports, not the one the page shell was rendered with.
  it.each([
    ["draft", ["Start Election"], ["Extend Election", "Conclude Election", "Tally Election"]],
    ["open", ["Extend Election", "Conclude Election"], ["Start Election", "Tally Election"]],
    ["closed", ["Tally Election"], ["Start Election", "Extend Election", "Conclude Election"]],
    ["tallied", [], ["Start Election", "Extend Election", "Conclude Election", "Tally Election"]],
  ])("shows the manager actions of a %s election", (status, shown, hidden) => {
    const wrapper = mount(ElectionActionCard, {
      props: {
        bootstrap: { ...bootstrap, manage },
        election: electionPayload({ status, auto_start_enabled: false, auto_end_enabled: false }),
      },
    });

    for (const label of shown) {
      expect(wrapper.text()).toContain(label);
    }
    for (const label of hidden) {
      expect(wrapper.text()).not.toContain(label);
    }
  });

  it("shows the automatic end flag the API reports", () => {
    const wrapper = mount(ElectionActionCard, {
      props: { bootstrap: { ...bootstrap, manage }, election: electionPayload({ auto_end_enabled: true }) },
    });

    expect(wrapper.get('[aria-label="Cancel automatic end"]').attributes("aria-pressed")).toBe("true");
  });
});
