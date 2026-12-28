import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, expect, it, vi } from "vitest";

import ElectionDetailSummaryPage from "../ElectionDetailSummaryPage.vue";

// Records whether anything imported the chart module: it holds all of Chart.js.
const chartModule = vi.hoisted(() => ({ loaded: false }));
vi.mock("../../shared/chart", () => {
  chartModule.loaded = true;
  return { Chart: vi.fn(function () { return { destroy: vi.fn() }; }) };
});

afterEach(() => {
  vi.unstubAllGlobals();
});

it("does not load Chart.js for an election without a turnout chart", async () => {
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    if (String(input).includes("/detail")) {
      return new Response(JSON.stringify({
        election: {
          id: 1,
          name: "Board election",
          description: "",
          url: "",
          status: "draft",
          start_datetime: "2026-04-01T10:00:00+00:00",
          end_datetime: "2026-04-10T10:00:00+00:00",
          viewer_timezone: "UTC",
          number_of_seats: 1,
          quorum: 10,
          algorithm_name: "Meek STV",
          algorithm_version: "2.0",
          eligible_group_cn: "voters",
          can_vote: false,
          credential_sent_to: null,
          credential_issued_at: null,
          eligibility_min_membership_age_days: 30,
          show_turnout_chart: false,
          turnout_stats: null,
          turnout_rows: [],
          exclusion_groups: [],
          election_is_finished: false,
          tally_winners: [],
          empty_seats: 0,
        },
      }));
    }
    return new Response(JSON.stringify({
      candidates: { items: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 30 } },
    }));
  }));

  const wrapper = mount(ElectionDetailSummaryPage, {
    props: {
      bootstrap: {
        infoApiUrl: "/api/v1/elections/1/detail",
        candidatesApiUrl: "/api/v1/elections/1/candidates",
        voteUrl: "/elections/1/vote/",
        membershipRequestUrl: "/membership/request/",
        auditLogUrl: "/elections/1/audit/",
        publicBallotsUrl: "/elections/1/public/ballots.json",
        publicAuditUrl: "/elections/1/public/audit.json",
        manage: null,
      },
    },
  });
  await flushPromises();
  await flushPromises();

  expect(wrapper.text()).toContain("Draft");
  expect(chartModule.loaded).toBe(false);
});
