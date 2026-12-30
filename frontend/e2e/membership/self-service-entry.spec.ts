import { expect, test } from "../support/test";

import { readSelfServiceResetState } from "./self-service-reset-state";
import { loginViaForm } from "../support/auth";
import { endingWith } from "../support/text";
import { profileRequestLink } from "../support/ui";

// As a user, I can open the membership request form, choose a membership type, and see conditional question sets.
test("membership-create-individual submits a new individual request and opens the pending detail view", async ({ page }) => {
  const resetState = readSelfServiceResetState();
  const actor = resetState.actors.regular01;

  await loginViaForm(page, actor.username, actor.password);

  await page.goto(resetState.routes.create);
  await expect(page.locator("[data-membership-request-form-root]")).toBeVisible();
  await page.locator('input[name="membership_type"][value="mirror"]').check();
  await expect(page.getByLabel(/domain name of the mirror/i)).toBeVisible();
  await expect(page.getByLabel(/link to your pull request/i)).toBeVisible();
  await page.locator('input[name="membership_type"][value="individual"]').check();
  await page
    .getByLabel(/summary of your contributions/i)
    .fill("I contributed docs and CI improvements for the Wave 7 browser slice.");
  await page.getByRole("button", { name: /submit request/i }).click();

  // The submit API answers with the new request's id, and the form opens its detail.
  await expect(page).toHaveURL(/\/membership\/request\/\d+\/?$/);
  await expect(page.getByText("Under review", { exact: true })).toBeVisible();
  await expect(page.getByText("We received your request.")).toBeVisible();

  await page.goto(actor.profile_route);
  await expect(profileRequestLink(page, /under review/i)).toBeVisible();
});

// As a user, I can open the membership request form, choose a membership type, and see conditional question sets.
test("membership-duplicate-individual hides the unavailable individual category and links to the existing pending request", async ({ page }) => {
  const resetState = readSelfServiceResetState();
  const actor = resetState.actors[resetState.requests.duplicate_pending.actor_username];
  const detailRoute = resetState.requests.duplicate_pending.detail_route;

  await loginViaForm(page, actor.username, actor.password);

  await page.goto(resetState.routes.create);
  await expect(page.locator("[data-membership-request-form-root]")).toBeVisible();
  await expect(page.locator('input[name="membership_type"][value="individual"]')).toHaveCount(0);
  await page.goto(actor.profile_route);

  await profileRequestLink(page, /under review/i).click();
  await expect(page).toHaveURL(endingWith(detailRoute));
  await expect(page.getByText("Under review", { exact: true })).toBeVisible();
});

// As a user, I can open the membership request form, choose a membership type, and see conditional question sets.
test("membership-organization-target-form submits an organization-target request and opens the pending detail view", async ({ page }) => {
  const resetState = readSelfServiceResetState();
  const actor = resetState.actors.regular01;
  const organization = resetState.organizations.representative_form_org;

  await loginViaForm(page, actor.username, actor.password);

  await page.goto(organization.request_route);
  await expect(page.locator("[data-membership-request-form-root]")).toBeVisible();
  await page.locator('input[name="membership_type"][value="gold"]').check();
  await expect(page.locator('[data-test="questions-sponsorship"]')).toBeVisible();
  await page.locator("#id_q_sponsorship_details").fill(
    "We sponsor release engineering and community events for the Wave 7 browser slice.",
  );
  await page.getByRole("button", { name: /submit request/i }).click();

  // The submit API answers with the new request's id, and the form opens its detail.
  await expect(page).toHaveURL(/\/membership\/request\/\d+\/?$/);
  await expect(page.getByText("Under review", { exact: true })).toBeVisible();

  await page.goto(organization.detail_route);
  await expect(page.getByRole("listitem").filter({ hasText: /Gold Sponsor/ })).toContainText("Under review");
});