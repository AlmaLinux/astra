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
  const match = value.match(/^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})(?::\d{2})?(?:\.\d+)?([+-]\d{2}:\d{2}|Z)?$/);
  if (!match) {
    return value;
  }
  const zone = !match[3] || match[3] === "Z" ? "UTC" : `UTC${match[3]}`;
  return `${match[1]} ${match[2]} ${zone}`;
}

function activeLeaveForm(page: Page, membershipTypeCode: string) {
  return page.locator(`form[data-membership-exit-form="${membershipTypeCode}"]`).first();
}

function membershipCardList(page: Page, title: string) {
  return page
    .locator('[data-settings-tab-pane="membership"] .card')
    .filter({ has: page.getByRole("heading", { name: title, exact: true }) })
    .getByRole("list");
}

// As an active member, I can open the settings membership tab and review my current membership details without shell errors.
test("membership-settings-shell renders the seeded membership tab without shell errors", async ({ page }) => {
  const resetState = readSelfServiceResetState();
  const settingsMembership = resetState.settings.membership;
  const actor = resetState.actors[settingsMembership.actor_username];

  await loginViaForm(page, actor.username, actor.password);
  await page.goto(settingsMembership.route);

  await expect(page.locator("[data-settings-root]")).toBeVisible();
  await expect(page.locator('[data-settings-tab-pane="membership"]')).toHaveClass(/active/);
  await expect(page.getByText("Loading settings...")).toHaveCount(0);
  await expect(
    page.getByText(
      "This action cannot be completed right now because AlmaLinux Accounts is temporarily unavailable.",
    ),
  ).toHaveCount(0);

  const activeMembership = settingsMembership.active_membership;
  const activeList = membershipCardList(page, "Active memberships");
  await expect(page.getByText(activeMembership.membership_type_name, { exact: true }).first()).toBeVisible();
  await expect(
    page.getByText(
      `Joined ${formatDate(activeMembership.created_at)}. Current term ends ${formatDate(activeMembership.expires_at)}.`,
      { exact: true },
    ),
  ).toBeVisible();
  await expect(activeList.getByRole("button", { name: "Leave membership", exact: true })).toHaveCount(1);
  // The exit form only renders once the member opens it.
  await expect(activeLeaveForm(page, activeMembership.terminate_membership_type_code)).toHaveCount(0);
});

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
    await expect(historyItem).toContainText(row.action_label);
  }

  const activeList = membershipCardList(page, "Active memberships");
  await activeList.getByRole("button", { name: "Leave membership", exact: true }).click();
  const leaveForm = activeLeaveForm(page, settingsMembership.active_membership.terminate_membership_type_code);
  await expect(leaveForm).toBeVisible();
  await expect(leaveForm.getByLabel(/why are you leaving this membership\?/i)).toBeVisible();
  await expect(leaveForm.getByLabel("Optional details", { exact: true })).toBeVisible();
  await expect(leaveForm.getByLabel(/current password/i)).toBeVisible();

  await leaveForm.getByLabel(/why are you leaving this membership\?/i).selectOption("privacy");
  await leaveForm.getByLabel("Optional details", { exact: true }).fill("E2E coverage for membership exit controls.");
  await leaveForm.getByLabel(/current password/i).fill(actor.password);

  await leaveForm.getByRole("button", { name: "Leave membership", exact: true }).click();

  await expect(page.locator("#main").getByText("Membership terminated.", { exact: true })).toBeVisible();
  await expect(leaveForm).toHaveCount(0);
  await expect(activeList.getByRole("button", { name: "Leave membership", exact: true })).toHaveCount(0);
  await expect(activeList.getByText("You do not have any active memberships.", { exact: true })).toBeVisible();

  await expect(historyHeading).toBeVisible();
  const terminationItem = historyItems.first();
  await expect(terminationItem).toContainText(settingsMembership.active_membership.membership_type_name);
  await expect(terminationItem).toContainText("Terminated");
});
