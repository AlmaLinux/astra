import { expect, test } from "../support/test";

import { readOrganizationsResetState } from "./resetState";
import { loginViaForm } from "../support/auth";
import { endingWith } from "../support/text";

// As a user following a claim token, I can claim an unclaimed organization and become its representative.
test("organizations-claim-happy-path uses the reset-issued claim URL and redirects to organization detail", async ({ page }) => {
  const resetState = readOrganizationsResetState();
  const actor = resetState.actors.claim_happy_actor;
  const claimRoute = resetState.claim_routes["organizations-claim-happy-path"];
  const expectedDetailPath = resetState.scenarios["organizations-claim-happy-path"].route_target;

  await loginViaForm(page, actor.username, actor.password);
  await page.goto(claimRoute);

  await expect(page.locator("[data-organization-claim-root]")).toBeVisible();
  await expect(page.getByText(resetState.organizations.claimable_org.name, { exact: true })).toBeVisible();
  await expect(page.getByText(resetState.organizations.claimable_org.business_contact_email, { exact: true })).toBeVisible();

  await Promise.all([
    page.waitForURL(endingWith(expectedDetailPath)),
    page.getByRole("button", { name: "Claim organization", exact: true }).click(),
  ]);

  await expect(page.locator("[data-organization-detail-root]")).toBeVisible();
  const said = page.locator("#main").getByText(`You now represent ${resetState.organizations.claimable_org.name}.`, { exact: true });
  await expect(said).toBeVisible();
  await page.reload();
  await expect(page.locator("[data-organization-detail-root]")).toBeVisible();
  await expect(said).toHaveCount(0);

  // The emailed link, opened again by the person who used it, leads back to the organization.
  await page.goto(claimRoute);
  await expect(page.getByText(`You already represent ${resetState.organizations.claimable_org.name}.`)).toBeVisible();
  await page.getByRole("link", { name: "Open the organization", exact: true }).click();
  await expect(page).toHaveURL(endingWith(expectedDetailPath));

  await page.goto("/organizations/claim/not-a-valid-token");
  await expect(page.getByText("This claim link no longer works.")).toBeVisible();
  await expect(page.getByRole("link", { name: "Contact the committee", exact: true })).toBeVisible();
});
