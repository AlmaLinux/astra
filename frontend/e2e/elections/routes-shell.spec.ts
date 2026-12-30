import { expect, test } from "../support/test";

import { readElectionsResetState } from "./resetState";
import { loginViaForm } from "../support/auth";
import { expectKeyboardToggle, expectNoSidewaysScroll } from "../support/ui";

const resetState = readElectionsResetState();

// As an ineligible viewer, I see the ineligible state and membership-request link rather than a vote CTA.
test("elections-vote-ineligible-state shows the membership-request action on the open election detail page", async ({ page }) => {
  const viewer = resetState.actors.viewer;

  await loginViaForm(page, viewer.username, viewer.password);
  await page.goto(resetState.routes.open_detail);

  const actionCard = page.locator("[data-election-action-card-vue-root]");
  await expect(actionCard).toBeVisible();
  await expect(actionCard.getByText("You're not eligible to vote in this election.", { exact: true })).toBeVisible();
  await expect(actionCard.getByRole("link", { name: "Request membership", exact: true })).toBeVisible();
  await expect(actionCard.getByRole("link", { name: "Vote", exact: true })).toHaveCount(0);
});

// As an election operator, I can use mounted detail-route action components for credential resend, extend end date, conclude, tally, candidate paging, and voter search/modals.
test("elections-detail-operator-actions loads credential resend controls and voter search/modals from the detail route", async ({ page }) => {
  const manager = resetState.actors.manager;

  await loginViaForm(page, manager.username, manager.password);
  await page.goto(resetState.scenarios["elections-detail-operator-actions"].route_target);

  await expect(page.locator("[data-election-detail-vue-root]")).toBeVisible();
  await expect(page.locator("[data-election-extend-action-vue-root]").getByRole("button", { name: "Extend election", exact: true })).toBeVisible();
  await expect(page.locator("[data-election-conclude-action-vue-root]").getByRole("button", { name: "Conclude election", exact: true })).toBeVisible();
  await expect(page.locator("[data-election-tally-action-vue-root]")).toHaveCount(0);
  await expect(page.locator("[data-election-action-card-vue-root]").getByTestId("send-reminder-pending-voters"))
    .toHaveText(/Remind \d+ voters?/);

  const voterGrid = page.locator("[data-election-eligible-voters-vue-root]");
  await expect(voterGrid).toBeVisible();
  await expect(voterGrid.getByText("Eligible voters", { exact: true })).toBeVisible();
  await expect(voterGrid.getByText("Ineligible voters", { exact: true })).toBeVisible();
  const collapseToggles = voterGrid.getByTitle("Expand or collapse this section");
  await expect(collapseToggles).toHaveCount(2);
  const voterCards = voterGrid.locator(".election-voter-card");

  const eligibleCard = voterCards.nth(0);
  await collapseToggles.nth(0).click();
  await expect(eligibleCard.getByRole("button", { name: "Send reminder", exact: true })).toBeVisible();
  await expect(page.locator("#resend-credential-username option")).toHaveCount(4);
  await expect(eligibleCard.locator(`a[href="/user/${manager.username}/"]`).first()).toBeVisible();

  const ineligibleCard = voterCards.nth(1);
  await collapseToggles.nth(1).click();
  await expect(ineligibleCard).toContainText("No ineligible voters found.");
});

// As a viewer or operator, I can open the turnout report page separately from election detail.
test("elections-turnout-report-shell renders the standalone turnout report table and chart", async ({ page }) => {
  const manager = resetState.actors.manager;

  await loginViaForm(page, manager.username, manager.password);

  const turnoutResponse = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/elections/reports/turnout") && response.request().method() === "GET";
  });

  await page.goto(resetState.routes.turnout_report);
  await expect(page.locator("[data-elections-turnout-report-vue-root]")).toBeVisible();
  await turnoutResponse;

  await expect(page.getByText("Cross-election turnout comparison", { exact: true })).toBeVisible();
  await expect(page.getByText("Turnout trend by election", { exact: true })).toBeVisible();
  await expect(page.getByText("Turnout % (count)", { exact: true })).toBeVisible();
  await expect(page.locator("canvas")).toBeVisible();
  await expect(page.locator(`a[href="${resetState.routes.tallied_detail}"]`)).toBeVisible();
  await expect(page.locator(`a[href="${resetState.elections.past_list_election.route}"]`)).toBeVisible();
});

// As an election operator using the keyboard, I can open and close the exclusion groups.
test("elections-edit-exclusion-groups-keyboard toggles once per press", async ({ page }) => {
  const manager = resetState.actors.manager;

  await loginViaForm(page, manager.username, manager.password);
  await page.goto(resetState.routes.edit_draft);
  const toggle = page.getByRole("button", { name: "Configure exclusion groups" });
  await expect(toggle).toHaveJSProperty("type", "button");
  await expectKeyboardToggle(toggle);
});

// As a viewer of a finished election, I can reach audit log and public ballots/audit artifact links.
test("elections-audit-log-finished-shell renders jump links and the tally Sankey chart on the audit route", async ({ page }) => {
  const manager = resetState.actors.manager;
  const talliedElectionId = resetState.elections.detail_tallied_election.id;

  await loginViaForm(page, manager.username, manager.password);

  const auditResponse = page.waitForResponse((response) => {
    return response.url().includes(`/api/v1/elections/${talliedElectionId}/audit-log`) && response.request().method() === "GET";
  });
  const summaryResponse = page.waitForResponse((response) => {
    return response.url().includes(`/api/v1/elections/${talliedElectionId}/audit-summary`) && response.request().method() === "GET";
  });

  await page.goto(resetState.routes.audit_tallied);
  await expect(page.locator("[data-election-audit-log-vue-root]")).toBeVisible();
  await auditResponse;
  await summaryResponse;

  await expect(page.getByRole("group", { name: "Jump to", exact: true })).toBeVisible();
  // The Vue derives jump links and their targets from the timeline's event types.
  await expect(page.getByRole("group", { name: "Jump to", exact: true }).getByRole("link", { name: "Results", exact: true })).toBeVisible();
  await expect(page.locator("#jump-tally-completed")).toContainText("Tally completed");
  await expect(page.getByRole("link", { name: "Back to election page", exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "Election algorithm, version 2.0", exact: true })).toHaveAttribute("href", "/elections/algorithm/2.0/");
  await expect(page.getByText("Quota (final)", { exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "Download ballots (JSON)", exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "Download audit log (JSON)", exact: true })).toBeVisible();
  const chart = page.locator("#tally-sankey-chart");
  const rounds = page.getByRole("table", { name: "Vote flow by round" });
  await expect(chart).toBeVisible();
  await expect(page.getByRole("link", { name: "Back to top", exact: true })).toBeVisible();

  // Wide: the chart fills a box of a set height, and the table is only there to be read out.
  await page.setViewportSize({ width: 1280, height: 900 });
  await expect.poll(async () => Math.round((await chart.boundingBox())!.height)).toBe(400);
  await expect(rounds).toHaveCount(1);
  expect((await rounds.locator("xpath=..").boundingBox())!.width).toBeLessThanOrEqual(1);

  // Phone: the table replaces the chart.
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(chart).toBeHidden();
  await expect(rounds.getByRole("columnheader", { name: "Round 1", exact: true })).toBeVisible();
  await expect(rounds.getByRole("cell", { name: "Elected", exact: true }).first()).toBeVisible();
  // How each candidate ended is in view: neither the page nor the table's box scrolls sideways.
  await expectNoSidewaysScroll(page);

  // On the narrowest phones the tie-break identifiers wrap instead of widening their table past its box.
  await page.setViewportSize({ width: 320, height: 700 });
  const tiebreaks = page.getByRole("table").filter({ hasText: "Tie-break UUID" });
  await expect.poll(() => tiebreaks.evaluate(
    (table) => table.getBoundingClientRect().width - table.parentElement!.getBoundingClientRect().width,
  )).toBeLessThanOrEqual(0.5);
  await expectNoSidewaysScroll(page);
});
