import { expect, test } from "../support/test";

import { readElectionsResetState } from "./resetState";
import { loginViaForm } from "../support/auth";
import { expectAccessible } from "../support/axe";
import { expectNoSidewaysScroll } from "../support/ui";

const resetState = readElectionsResetState();

// As a manager on a phone, I can read each election's turnout as a block, its date beside its name.
test("elections-turnout-report-phone shows blocks and keeps each start date on one line", async ({ page }) => {
  const manager = resetState.actors.manager;

  await page.setViewportSize({ width: 390, height: 844 });
  await loginViaForm(page, manager.username, manager.password);
  await page.goto(resetState.routes.turnout_report);
  const date = page.locator("tbody tr").first().locator("td").nth(1);
  await expect(date).toBeVisible();
  const lines = await date.evaluate((cell) => {
    const range = document.createRange();
    range.selectNodeContents(cell);
    return new Set(Array.from(range.getClientRects(), (rect) => Math.round(rect.top))).size;
  });
  expect(lines).toBe(1);

  await expectNoSidewaysScroll(page);
  const cells = page.locator("tbody tr").first().getByRole("cell");
  const name = (await cells.first().boundingBox())!;
  const status = (await cells.nth(2).boundingBox())!;
  expect(status.y).toBeGreaterThanOrEqual(name.y + name.height);
  await expect(page.getByRole("columnheader", { name: "Eligible voters" })).toBeAttached();
});

// As a manager on a laptop, I see every turnout column without scrolling sideways.
test("elections-turnout-report-desktop fits the whole table in its card", async ({ page }) => {
  const manager = resetState.actors.manager;

  await page.setViewportSize({ width: 1280, height: 900 });
  await loginViaForm(page, manager.username, manager.password);
  await page.goto(resetState.routes.turnout_report);
  await expect(page.locator("tbody tr").first()).toBeVisible();
  const overflow = await page.locator(".table-responsive").evaluate((box) => box.scrollWidth - box.clientWidth);
  expect(overflow).toBeLessThanOrEqual(0);
});

// As a user, I can browse open and past elections.
test("elections-list-manager-draft-routing routes draft rows to edit while keeping published rows on detail", async ({ page }) => {
  const manager = resetState.actors.manager;

  await loginViaForm(page, manager.username, manager.password);
  await page.goto(resetState.scenarios["elections-list-manager-draft-routing"].route_target);
  await expect(page.locator("[data-elections-vue-root]")).toBeVisible();

  const drafts = page.locator(".card", { has: page.getByRole("heading", { name: "Drafts", exact: true }) });
  await expect(drafts.locator(`a[href="${resetState.elections.draft_manager_election.route}"]`)).toBeVisible();
  await expect(drafts.locator(`a[href="${resetState.elections.manager_open_election.route}"]`)).toHaveCount(0);
  await expect(page.locator(`a[href="${resetState.elections.manager_open_election.route}"]`)).toBeVisible();
});

// As a viewer of a finished election, I can reach audit log and public ballots/audit artifact links.
test("elections-detail-tallied-results renders winners, turnout history, and follow-through links without traversing them", async ({ page }) => {
  const manager = resetState.actors.manager;
  const electionId = resetState.elections.detail_tallied_election.id;

  await loginViaForm(page, manager.username, manager.password);

  const detailResponse = page.waitForResponse((response) => {
    return response.url().includes(`/api/v1/elections/${electionId}/detail`) && response.request().method() === "GET";
  });
  const candidatesResponse = page.waitForResponse((response) => {
    return response.url().includes(`/api/v1/elections/${electionId}/candidates`) && response.request().method() === "GET";
  });

  await page.goto(resetState.scenarios["elections-detail-tallied-results"].route_target);
  await expect(page.locator("[data-election-detail-vue-root]")).toBeVisible();
  await detailResponse;
  await candidatesResponse;

  await expect(page.getByText("Wave 6 Tallied Election", { exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Results", exact: true })).toBeVisible();
  await expect(page.locator(`a[href="/user/alice/"]`).first()).toBeVisible();
  await expect(page.getByText("Empty seats: 1", { exact: true })).toBeVisible();
  await expect(page.getByText("Ballots submitted over time (including superseded ballots)", { exact: true })).toBeVisible();
  await expect(page.locator("canvas")).toBeVisible();
  const actionCard = page.locator("[data-election-action-card-vue-root]");
  await expect(actionCard.getByRole("link", { name: "View audit log", exact: true })).toBeVisible();
  await expect(actionCard.getByRole("link", { name: "Download ballots (JSON)", exact: true })).toBeVisible();
  await expect(actionCard.getByRole("link", { name: "Download audit log (JSON)", exact: true })).toBeVisible();
});
// As anyone using assistive technology or the keyboard, the election pages give me nothing axe objects to.
const tallied = resetState.elections.detail_tallied_election;
// Each page with something that only shows once it has its data.
for (const [name, path, ready] of [
  ["list", "/elections/", ".app-content a[href^='/elections/']"],
  ["tallied election", tallied.route, "[data-election-detail-vue-root] .card"],
  ["open election", resetState.elections.manager_open_election.route, "[data-election-detail-vue-root] .card"],
  ["audit log", `${tallied.route}audit/`, "[data-election-audit-log-root] .card"],
  ["draft editor", resetState.elections.draft_manager_election.route, "[data-election-edit-root] form"],
  ["turnout report", resetState.routes.turnout_report, "tbody tr"],
  ["ballot verification", "/elections/ballot/verify/", ".app-content form input:visible"],
]) {
  test(`elections-accessibility ${name}`, async ({ page }) => {
    const manager = resetState.actors.manager;
    await loginViaForm(page, manager.username, manager.password);
    await page.goto(path);
    await expect(page.locator(ready).first()).toBeVisible();
    await expectAccessible(page);
  });
}
