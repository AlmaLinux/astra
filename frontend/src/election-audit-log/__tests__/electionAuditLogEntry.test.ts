import { afterEach, describe, expect, it, vi } from "vitest";

import { mountElectionAuditLogPage } from "../../entrypoints/electionAuditLog";
import { buildRoot } from "../../__tests__/helpers";

describe("mountElectionAuditLogPage", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
  });

  it("mounts when required election audit bootstrap data exists", () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string | URL | Request) => {
        if (String(url).includes("audit-summary")) {
          return new Response(
            JSON.stringify({
              summary: { ballots_cast: 0, votes_cast: 0, quota: null, empty_seats: 0, tally_elected_users: [], sankey_flows: [], sankey_elected_nodes: [], sankey_eliminated_nodes: [], candidates: [] },
            }),
          );
        }
        return new Response(
          JSON.stringify({
            audit_log: { items: [], pagination: { count: 0, page: 1, num_pages: 1, page_size: 60 } },
          }),
        );
      }),
    );

    const root = buildRoot("data-election-audit-log-root", {
      "data-election-audit-log-api-url": "/api/v1/elections/1/audit-log",
      "data-election-audit-summary-api-url": "/api/v1/elections/1/audit-summary",
      "data-election-audit-detail-url": "/elections/1/",
      "data-election-audit-algorithm-url": "/elections/algorithm/",
      "data-election-audit-public-ballots-url": "/elections/1/public/ballots.json",
      "data-election-audit-public-audit-url": "/elections/1/public/audit.json",
      "data-election-audit-election-name": "Board election",
      "data-election-audit-election-status": "tallied",
      "data-election-audit-start-datetime": "2026-04-01T10:00:00+00:00",
      "data-election-audit-end-datetime": "2026-04-10T10:00:00+00:00",
      "data-election-audit-number-of-seats": "2",
      "data-election-audit-algorithm-name": "Meek STV",
      "data-election-audit-algorithm-version": "1.0",
      "data-election-audit-election-id": "1",
      "data-verification-source-url": "https://github.com/AlmaLinux/astra/blob/abc123/",
      "data-verification-ballot-hash-url": "/static/verify-ballot-hash.py",
      "data-verification-ballot-chain-url": "/static/verify-ballot-chain.py",
      "data-verification-audit-log-url": "/static/verify-audit-log.py",
      "data-verification-tally-url": "/static/verify-tally.py",
    });

    const app = mountElectionAuditLogPage(root);

    expect(app).not.toBeNull();
    expect(root.querySelector("[data-election-audit-log-vue-root]")).not.toBeNull();
  });
});