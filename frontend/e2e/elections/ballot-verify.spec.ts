import type { Response } from "@playwright/test";

import { expectAccessible } from "../support/axe";
import { expect, test } from "../support/test";

import { readElectionsResetState } from "./resetState";

const resetState = readElectionsResetState();

// The receipt travels in the POST body, never in the URL.
function isVerifyLookup(response: Response, receipt: string): boolean {
  const request = response.request();
  return (
    response.url().endsWith("/api/v1/elections/ballot/verify")
    && request.method() === "POST"
    && (request.postData() ?? "").includes(receipt)
  );
}

// As a user verifying a ballot receipt, I can use the ballot-verification route without leaving the browser shell blind to throttling or tally state.
test("elections-ballot-verify-closed-public-state shows the recorded-and-locked branch for the seeded closed receipt", async ({ page }) => {
  const electionId = resetState.elections.past_list_election.id;
  const receipt = resetState.receipts.verify_closed_receipt.ballot_hash;

  await page.goto(resetState.scenarios["elections-ballot-verify-closed-public-state"].route_target);
  await expect(page.locator("[data-ballot-verify-vue-root]")).toBeVisible();

  const closedResponse = page.waitForResponse((response) => {
    return isVerifyLookup(response, receipt);
  });
  await page.getByLabel("Ballot receipt code", { exact: true }).fill(receipt);
  await page.getByRole("button", { name: "Verify", exact: true }).click();
  await closedResponse;

  await expect(page.locator("[data-ballot-answer] strong")).toHaveText("This ballot is recorded. The votes haven't been counted yet.");
  await page.getByText("Details and public ledger", { exact: true }).click();
  await expect(page.getByText("Yes: a ballot with this receipt code is recorded for this election.", { exact: true })).toBeVisible();
  await expect(page.getByText("This ballot is recorded and locked and will be included in the upcoming tally.", { exact: true })).toBeVisible();
  await expect(page.locator(`a[href="/elections/${electionId}/public/ballots.json"]`)).toBeVisible();
  await expect(page.locator(`a[href="/elections/${electionId}/audit/"]`)).toBeVisible();
  await page.getByText("Check the count yourself (scripts)", { exact: true }).click();
  await expectAccessible(page);
});