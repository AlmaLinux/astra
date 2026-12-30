import { type Page } from "@playwright/test";
import { expect, test } from "../support/test";

import { readSelfServiceResetState } from "./self-service-reset-state";
import { loginViaForm } from "../support/auth";

function formatDate(value: string | null): string {
  if (!value) {
    return "";
  }
  return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" }).format(new Date(value));
}

function formatDateTime(value: string): string {
  return `${formatDate(value)}, ${new Date(value).toISOString().slice(11, 16)} UTC`;
}

function leaveDialog(page: Page, membershipTypeName: string) {
  return page.getByRole("dialog", { name: `Leave ${membershipTypeName} membership?` });
}

function membershipCardList(page: Page, title: string) {
  return page
    .locator('[data-settings-tab-pane="membership"] .card')
    .filter({ has: page.getByRole("heading", { name: title, exact: true }) })
    .getByRole("list");
}

const EVENT_WORDS: Record<string, string> = { requested: "Request sent", approved: "Request approved" };

// As a user, I can leave an active membership from settings.
test("membership-settings-history-and-exit-controls can leave the seeded membership", async ({ page }) => {
  const resetState = readSelfServiceResetState();
  const settingsMembership = resetState.settings.membership;
  const actor = resetState.actors[settingsMembership.actor_username];

  await loginViaForm(page, actor.username, actor.password);
  await page.goto(settingsMembership.route);

  const membershipPane = page.locator('[data-settings-tab-pane="membership"]');
  const historyHeading = membershipPane.getByRole("heading", { name: "Recent history", exact: true });
  const historyItems = membershipCardList(page, "Recent history").getByRole("listitem");

  await expect(historyHeading).toBeVisible();

  // Each row assertion retries until the fetched history has rendered that row, so a short history fails here.
  for (const [index, alias] of settingsMembership.ordered_history_aliases.entries()) {
    const row = settingsMembership.history_rows[alias];
    const historyItem = historyItems.nth(index);
    await expect(historyItem).toContainText(row.membership_type_name);
    await expect(historyItem).toContainText(formatDateTime(row.created_at));
    // An entry about a request reads as what happened to it.
    await expect(historyItem).toContainText(EVENT_WORDS[row.action] ?? row.action_label);
  }

  const activeList = membershipCardList(page, "Active memberships");
  await activeList.getByRole("button", { name: "Leave membership", exact: true }).click();
  const dialog = leaveDialog(page, settingsMembership.active_membership.membership_type_name);
  await expect(dialog).toContainText("ends as soon as you confirm. It would otherwise run until");
  await dialog.getByLabel(/why are you leaving\?/i).selectOption("privacy");
  await dialog.getByLabel("Anything to add? (optional)", { exact: true }).fill("E2E coverage for membership exit controls.");
  await dialog.getByLabel(/current password/i).fill(actor.password);

  await dialog.getByRole("button", { name: "Leave membership", exact: true }).click();

  await expect(page.locator("#main").getByText(`You left on ${formatDate(new Date().toISOString())}.`, { exact: true })).toBeVisible();
  await expect(dialog).toHaveCount(0);
  await expect(activeList.getByRole("button", { name: "Leave membership", exact: true })).toHaveCount(0);
  await expect(activeList.getByText("You do not have any active memberships.", { exact: true })).toBeVisible();

  await expect(historyHeading).toBeVisible();
  const terminationItem = historyItems.first();
  await expect(terminationItem).toContainText(settingsMembership.active_membership.membership_type_name);
  await expect(terminationItem).toContainText(`You left on ${formatDate(new Date().toISOString())}`);
});
