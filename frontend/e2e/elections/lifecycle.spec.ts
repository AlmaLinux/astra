import { type Page } from "@playwright/test";
import { expect, test } from "../support/test";

import { readElectionsResetState } from "./resetState";
import { loginViaForm } from "../support/auth";
import { expectMailProgressToComplete, selectFromSelect2 } from "../support/ui";

const resetState = readElectionsResetState();

const CREDENTIAL_EMAILS_SENT = /\d+ of \d+ credential emails? queued/;
// How long a large-electorate mail run may take, within the 30 s test timeout. It normally needs
// well under half of this, so running out means delivery got much slower.
const LARGE_RUN_TIMEOUT_MS = 20_000;

test.describe.configure({ mode: "serial" });

// As an election operator, I can save a draft election before it is open.
// As an election operator, I can manage candidates and exclusion groups from the edit route.
// As an election operator, I can save the default credential email but not write my own.
test("elections-edit-manage-candidates-exclusion-groups-and-email opens the draft editor affordances and saves a bounded draft change", async ({ page }) => {
  const manager = resetState.actors.manager;

  await loginViaForm(page, manager.username, manager.password);
  await page.goto(resetState.routes.edit_draft);

  await expect(page.getByRole("heading", { name: "Election edit", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Add candidate", exact: true }).click();
  await selectFromSelect2(page, "candidates-0-freeipa_username", "regular18");
  await selectFromSelect2(page, "candidates-0-nominated_by", "regular19");
  await page.locator('textarea[name="candidates-0-description"]').fill("Lifecycle candidate.");

  await page.getByRole("button", { name: /Configure exclusion groups/i }).click();
  await page.getByRole("button", { name: "Add exclusion group", exact: true }).click();
  await page.locator('input[name="groups-0-name"]').fill("Lifecycle Group");
  await page.locator('input[name="groups-0-max_elected"]').fill("1");
  await page.locator('select[name="groups-0-candidate_usernames"]').selectOption("regular18");

  const subjectField = page.getByRole("textbox", { name: "Subject:", exact: true });
  const defaultSubject = await subjectField.inputValue();
  await page.getByRole("button", { name: "Save Draft", exact: true }).click();

  // The draft saves in place; the editor then shows what the server stored.
  await expect(page.locator("#main").getByText("Draft saved.", { exact: true })).toBeVisible();
  await expect(subjectField).toHaveValue(defaultSubject);
  await expect(page.locator('select[name="candidates-0-freeipa_username"]')).toHaveValue("regular18");
  await expect(page.locator('input[name="groups-0-name"]')).toHaveValue("Lifecycle Group");

  // Writing the credential email needs the system email template permission, which this manager lacks.
  await subjectField.fill("Wave 7 lifecycle credential email");
  await page.getByRole("button", { name: "Save Draft", exact: true }).click();
  await expect(
    page.locator("#main").getByText("Writing a custom voting email needs the system email template permission.", { exact: true }),
  ).toBeVisible();

  await page.reload();
  await expect(page.locator('select[name="candidates-0-freeipa_username"]')).toHaveValue("regular18");
  await expect(page.locator('input[name="groups-0-name"]')).toHaveValue("Lifecycle Group");
  await expect(page.getByRole("textbox", { name: "Subject:", exact: true })).toHaveValue(defaultSubject);
});

// As an election operator without the send-mail permission, I can compose the credential email
// but cannot save over or add to the shared email templates.
test("elections-edit-template-saving-needs-send-mail offers no template saving to an election-only manager", async ({ page }) => {
  const manager = resetState.actors.manager;

  await loginViaForm(page, manager.username, manager.password);
  await page.goto(resetState.routes.edit_draft);
  await expect(page.getByRole("heading", { name: "Election edit", exact: true })).toBeVisible();

  await expect(page.locator('select[name="email_template_id"]')).toBeVisible();
  await expect(page.locator('[data-compose-action="save"]')).toHaveCount(0);
  await expect(page.locator('[data-compose-action="save-as"]')).toHaveCount(0);
});

// As an election operator, I can start a draft election through an explicit confirmation modal.
test("elections-edit-draft-save-and-start opens the draft start confirmation modal without mutating the shared fixture", async ({ page }) => {
  const manager = resetState.actors.manager;

  await loginViaForm(page, manager.username, manager.password);
  await page.goto(resetState.routes.edit_draft);

  // Opening the dialog only reads the start preview; nothing is committed until
  // the confirmation button is pressed, so the shared draft stays untouched.
  await page.getByRole("button", { name: "Start Election", exact: true }).click();
  const confirmModal = page.locator("#start-election-modal");
  await expect(confirmModal).toBeVisible();
  await expect(confirmModal).toContainText("This will open the election and email voting credentials to all eligible voters.");
  await expect(confirmModal).toContainText("Eligible voters:");
  await confirmModal.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(confirmModal).toHaveCount(0);

  await page.reload();
  await expect(page.getByRole("heading", { name: "Election edit", exact: true })).toBeVisible();
});

// As an election operator starting an election with a large electorate, I can watch
// credential delivery progress instead of wondering whether my click registered.
test("elections-start-large-electorate-progress reports credential delivery progress to completion", async ({ page }) => {
  const manager = resetState.actors.manager;
  const electorateSize = resetState.large_electorate_size;

  await loginViaForm(page, manager.username, manager.password);
  await page.goto(resetState.routes.edit_large_start);

  // The start control relabels itself while running, so address it structurally.
  const startButton = page.locator("[data-election-start-automation-vue-root] button.btn-success");
  await startButton.click();

  const confirmModal = page.locator("#start-election-modal");
  await expect(confirmModal).toBeVisible();
  await expect(confirmModal).toContainText("vacant seat");
  await expect(confirmModal.locator(".js-eligible-voters-count")).toHaveText(String(electorateSize));

  await confirmModal.locator("#start-election-submit").click();

  const counts = page.locator("[data-mail-progress-counts]");
  await expect(counts).toBeVisible();
  await expect(counts).toContainText(new RegExp(`\\d+ of ${electorateSize} credential emails queued`));

  // A second click while delivery runs must not start anything again.
  await expect(startButton).toHaveText("Starting...");
  await expect(startButton).toBeDisabled();

  const progressModal = page.locator("[data-election-start-automation-vue-root] .modal").filter({ has: counts });
  await expect(progressModal.locator(".modal-title")).toHaveText("Starting election...");

  const continueButton = page.locator("[data-mail-progress-continue]");
  await expect(continueButton).toBeEnabled({ timeout: LARGE_RUN_TIMEOUT_MS });
  await expect(progressModal.locator(".modal-title")).toHaveText("Election started");
  await expect(progressModal.locator(".progress-bar")).toHaveText("100%");
  await expect(counts).toContainText(`${electorateSize} of ${electorateSize} credential emails queued`);

  await continueButton.click();
  await expect(page.getByRole("button", { name: "Conclude Election", exact: true })).toBeVisible();
});

// As an election operator, I can close an open election with or without immediate tally.
test("elections-close-and-tally-modal exercises the typed-confirm conclude and tally modals without submitting them", async ({ page }) => {
  const manager = resetState.actors.manager;

  await loginViaForm(page, manager.username, manager.password);
  await page.goto(resetState.routes.open_detail);

  await page.locator("[data-election-conclude-action-vue-root]").getByRole("button", { name: "Conclude Election", exact: true }).click();
  await expect(page.locator("#conclude-submit")).toBeDisabled();
  await page.getByText("Close election, but do not tally votes", { exact: true }).click();
  await expect(page.locator("#conclude-skip-tally")).toBeChecked();
  await page.locator("#conclude-confirm").fill(resetState.elections.detail_open_election.name);
  // The seeded open election has no ballots, so its quorum is unmet and needs its own confirmation.
  await expect(page.locator("#conclude-submit")).toBeDisabled();
  await page.locator("#conclude-confirm-without-quorum").check();
  await expect(page.locator("#conclude-submit")).toBeEnabled();
  await page.locator("[data-election-conclude-action-vue-root]").getByRole("button", { name: "Cancel", exact: true }).click();

  await page.goto(resetState.elections.past_list_election.route);
  await page.locator("[data-election-tally-action-vue-root]").getByRole("button", { name: "Tally Election", exact: true }).click();
  await expect(page.locator("#tally-submit")).toBeDisabled();
  await page.locator("#tally-confirm").fill(resetState.elections.past_list_election.name);
  await expect(page.locator("#tally-submit")).toBeEnabled();
  await page.locator("[data-election-tally-action-vue-root]").getByRole("button", { name: "Cancel", exact: true }).click();
});

// As a voter, auditor, or operator, I can open the election algorithm page and follow the verification resources it publishes.
test("elections-algorithm-shell opens the standalone algorithm page and verification-resource links", async ({ page }) => {
  const manager = resetState.actors.manager;

  await loginViaForm(page, manager.username, manager.password);
  await page.goto(resetState.routes.algorithm);
  await expect(page.locator("[data-election-algorithm-root]")).toBeVisible();
  // The bare URL leads to the current version's page, which links the other version.
  await expect(page).toHaveURL(/\/elections\/algorithm\/2\.0\/$/);
  await expect(page.getByText("Meek STV (PR Foundation reference rule, with exclusion groups), version 2.0", { exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "version 1.0", exact: true }).first()).toHaveAttribute("href", "/elections/algorithm/1.0/");
  for (const script of ["verify-ballot-hash.py", "verify-ballot-chain.py", "verify-audit-log.py", "verify-tally.py"]) {
    await expect(page.locator(`a[href$="/astra_app/core/static/${script}"]`)).toBeVisible();
    await expect(page.locator(`a[href$="/static/${script}"]:not([href*="astra_app"])`)).toBeVisible();
  }
  await page.goto("/elections/algorithm/1.0/");
  await expect(page.getByText("Meek STV (High-Precision Variant), version 1.0", { exact: true })).toBeVisible();
  await expect(page.locator("[data-election-algorithm-version-notice]")).toContainText("no longer used for new elections");
});

// As a voter, I can open the vote page, enter my credential, rank candidates, inspect vote-weight tooltip details, submit a ballot, and copy the ballot receipt.
test("elections-vote-ranking-submit-and-copy-receipt submits a ranked ballot and copies the resulting receipt", async ({ page }) => {
  const manager = resetState.actors.manager;
  const credential = resetState.credentials.open_manager_credential.public_id;
  const electionId = resetState.elections.detail_open_election.id;

  await loginViaForm(page, manager.username, manager.password);

  const loadResponse = page.waitForResponse((response) => {
    return response.url().includes(`/api/v1/elections/${electionId}/vote`) && response.request().method() === "GET";
  });

  await page.goto(`${resetState.routes.open_vote}#credential=${credential}`);
  await expect(page.locator("[data-election-vote-vue-root]")).toBeVisible();
  await loadResponse;

  await expect(page.getByLabel("Voting credential")).toHaveValue(credential);
  await expect.poll(async () => page.evaluate(() => window.location.hash)).toBe("");

  // A ranked candidate leaves the list of those still to add.
  const addButtons = page.getByRole("button", { name: "Add to ranking", exact: true });
  await addButtons.first().click();
  await addButtons.first().click();
  await page.locator("#election-ranking-list").getByRole("button", { name: /^Move .+ up$/ }).last().click();

  const submitResponse = page.waitForResponse((response) => {
    return response.url().includes(`/api/v1/elections/${electionId}/vote/submit`) && response.request().method() === "POST";
  });
  await page.getByRole("button", { name: "Submit vote", exact: true }).click();
  await submitResponse;

  const receiptInput = page.locator("#election-receipt");
  await expect(page.locator("#election-vote-result")).toContainText("Your vote was recorded.");
  await expect(receiptInput).toBeVisible();
  await expect(receiptInput).toHaveValue(/[a-f0-9]{64}/);

  const receiptValue = await receiptInput.inputValue();
  await page.getByRole("button", { name: "Copy", exact: true }).click();
  await expect(page.locator("#election-vote-result")).toContainText("Ballot receipt code copied to clipboard.");
  await expect(page.locator("#election-receipt-verify")).toHaveAttribute("href", `${resetState.routes.ballot_verify}#receipt=${receiptValue}`);

  // Verifying while the election is still open: the result must not link to pages that only exist once
  // voting ends (the shared link check fails the test on any link that doesn't resolve).
  // The link opens a new tab, so follow its URL in this page.
  await page.goto(`${resetState.routes.ballot_verify}#receipt=${receiptValue}`);
  await expect(page.locator("#main")).toContainText("still open");
  // The page took the receipt out of the address bar.
  expect(new URL(page.url()).hash).toBe("");
});

// As a voter on a phone, I reach the candidates before the submit button.
test("elections-vote-phone-order reaches Add to ranking before Submit with the keyboard", async ({ page }) => {
  const manager = resetState.actors.manager;

  await page.setViewportSize({ width: 390, height: 844 });
  await loginViaForm(page, manager.username, manager.password);
  await page.goto(resetState.routes.open_vote);

  // A disabled Submit is not in the tab order: rank one candidate and fill the credential to enable it.
  await page.getByRole("button", { name: "Add to ranking", exact: true }).first().click();
  await page.getByLabel("Voting credential").fill("not-submitted");

  await page.getByRole("link", { name: "Back to election detail", exact: true }).focus();
  const reached: string[] = [];
  for (let presses = 0; presses < 30 && reached.length < 2; presses += 1) {
    await page.keyboard.press("Tab");
    const focused = await page.evaluate(() => document.activeElement?.textContent?.trim() ?? "");
    if (focused === "Add to ranking" || focused === "Submit vote") {
      reached.push(focused);
    }
  }
  expect(reached).toEqual(["Add to ranking", "Submit vote"]);
});

// --- Election email send controls ---

async function expandEligibleVotersCard(page: Page): Promise<void> {
  // Wait for the detail Vue app to mount so the page is fully rendered.
  await expect(page.locator("[data-election-detail-vue-root]")).toBeVisible();

  const votersRoot = page.locator("[data-election-eligible-voters-vue-root]");
  await expect(votersRoot).toBeAttached();

  const eligibleCard = votersRoot.locator("#eligible-voters-card");

  // Click the AdminLTE collapse widget button to expand the card.
  await eligibleCard.locator("[data-lte-toggle='card-collapse']").click();
  // Only the card's own body: the voter widgets inside it are .card-body too.
  await expect(eligibleCard.locator(":scope > .card-body")).toBeVisible({ timeout: 5_000 });

  // The resend controls only render once the eligible voters API returns
  // the usernames list, so this wait confirms the data has loaded.
  await expect(eligibleCard.locator("[data-election-credential-resend-vue-root]")).toBeVisible({ timeout: 10_000 });
}

// As an election operator, I can send credential reminders to one or all eligible voters of an open election.
test("elections-email-open-reminder sends a credential reminder to one user and to all eligible voters", async ({ page }) => {
  const manager = resetState.actors.manager;
  const electionId = resetState.elections.detail_open_election.id;

  await loginViaForm(page, manager.username, manager.password);
  await page.goto(resetState.routes.open_detail);

  await expandEligibleVotersCard(page);

  const controls = page.locator("[data-election-credential-resend-vue-root]");

  // Open elections should show "Send reminder" labels.
  const singleButton = controls.getByTestId("send-reminder-single");
  const allButton = controls.getByTestId("send-reminder-all");
  await expect(singleButton).toContainText("Send reminder");
  await expect(allButton).toContainText("Send reminder to all");

  // --- Send to a single user ---
  const select = controls.locator("#resend-credential-username");
  await select.selectOption({ index: 1 });
  await expect(singleButton).toBeEnabled();
  await singleButton.click();

  const modal = controls.locator(".modal.d-block");
  await expect(modal).toBeVisible();
  await expect(modal.locator("> .modal-dialog .modal-title").first()).toContainText("Send credential reminder to");
  await expect(modal.locator("> .modal-dialog > .modal-content > .modal-body")).toContainText("unique voting credential and link");

  // Intercept the send API and click confirm.
  const singleSendPromise = page.waitForResponse((response) =>
    response.url().includes(`/api/v1/elections/${electionId}/send-mail-credentials`)
    && response.request().method() === "POST",
  );
  await modal.getByTestId("send-credentials-confirm").click();
  const singleSendResponse = await singleSendPromise;
  const singlePayload = await singleSendResponse.json() as { ok: boolean; recipient_count: number };
  expect(singlePayload.ok).toBe(true);
  expect(singlePayload.recipient_count).toBe(1);

  // Modal should close, success message should appear.
  await expect(modal).not.toBeVisible();
  await expect(controls.locator("[role='status']")).toBeVisible();

  // --- Send to all, which reports delivery progress ---
  await allButton.click();
  await expect(modal).toBeVisible();
  await expect(modal.locator("> .modal-dialog .modal-title").first()).toContainText("Send credential reminder to all");

  const allSendPromise = page.waitForResponse((response) =>
    response.url().includes(`/api/v1/elections/${electionId}/send-mail-credentials`)
    && response.request().method() === "POST",
  );
  await modal.getByTestId("send-credentials-confirm").click();
  const allSendResponse = await allSendPromise;
  const allPayload = await allSendResponse.json() as { ok: boolean; recipient_count: number };
  expect(allPayload.ok).toBe(true);
  expect(allPayload.recipient_count).toBeGreaterThanOrEqual(2);

  await expectMailProgressToComplete(controls, CREDENTIAL_EMAILS_SENT);
  await expect(controls.locator("[role='status']")).toBeVisible();
});

// As an election operator, reminding a large electorate reports the same delivery progress a start does.
test("elections-remind-large-electorate-progress reports reminder delivery progress to completion", async ({ page }) => {
  const manager = resetState.actors.manager;
  const electorateSize = resetState.large_electorate_size;

  await loginViaForm(page, manager.username, manager.password);
  await page.goto(resetState.routes.detail_large_start);

  await expandEligibleVotersCard(page);

  const controls = page.locator("[data-election-credential-resend-vue-root]");
  const allButton = controls.getByTestId("send-reminder-all");
  await allButton.click();

  const composeModal = controls.locator(".modal.d-block");
  await expect(composeModal.locator("> .modal-dialog .modal-title").first())
    .toContainText(`Send credential reminder to all ${electorateSize} eligible voters`);
  await composeModal.getByTestId("send-credentials-confirm").click();

  const counts = controls.locator("[data-mail-progress-counts]");
  await expect(counts).toContainText(new RegExp(`\\d+ of ${electorateSize} credential emails queued`));
  await expect(controls.locator(".modal-title")).toHaveText("Sending credential reminders...");

  // A second click while delivery runs must not start anything again.
  await expect(allButton).toBeDisabled();

  const continueButton = controls.locator("[data-mail-progress-continue]");
  await expect(continueButton).toBeEnabled({ timeout: LARGE_RUN_TIMEOUT_MS });
  await expect(controls.locator(".modal-title")).toHaveText("Reminders queued");
  await expect(controls.locator(".progress-bar")).toHaveText("100%");
  await expect(counts).toContainText(`${electorateSize} of ${electorateSize} credential emails queued`);

  await continueButton.click();
  await expect(controls.locator("[role='status']")).toContainText(`${electorateSize} recipients`);
});

// As an election operator, I can send a general email to eligible voters of a closed election.
test("elections-email-closed-send sends an email to one user and to all eligible voters of a closed election without credential context", async ({ page }) => {
  const manager = resetState.actors.manager;
  const closedElection = resetState.elections.past_list_election;

  await loginViaForm(page, manager.username, manager.password);
  await page.goto(resetState.routes.closed_detail);

  await expandEligibleVotersCard(page);

  const controls = page.locator("[data-election-credential-resend-vue-root]");

  // Closed elections should show "Send email" labels (not "Send reminder").
  const singleButton = controls.getByTestId("send-reminder-single");
  const allButton = controls.getByTestId("send-reminder-all");
  await expect(singleButton).toContainText("Send email");
  await expect(allButton).toContainText("Send email to all");

  // --- Send to a single user ---
  const select = controls.locator("#resend-credential-username");
  await select.selectOption({ index: 1 });
  await expect(singleButton).toBeEnabled();
  await singleButton.click();

  const modal = controls.locator(".modal.d-block");
  await expect(modal).toBeVisible();
  await expect(modal.locator("> .modal-dialog .modal-title").first()).toContainText("Send email to");
  await expect(modal.locator("> .modal-dialog > .modal-content > .modal-body")).not.toContainText("unique voting credential");

  const singleSendPromise = page.waitForResponse((response) =>
    response.url().includes(`/api/v1/elections/${closedElection.id}/send-mail-credentials`)
    && response.request().method() === "POST",
  );
  await modal.getByTestId("send-credentials-confirm").click();
  const singleSendResponse = await singleSendPromise;
  const singlePayload = await singleSendResponse.json() as { ok: boolean; recipient_count: number };
  expect(singlePayload.ok).toBe(true);
  expect(singlePayload.recipient_count).toBe(1);

  await expect(modal).not.toBeVisible();
  await expect(controls.locator("[role='status']")).toBeVisible();

  // --- Send to all ---
  await allButton.click();
  await expect(modal).toBeVisible();
  await expect(modal.locator("> .modal-dialog .modal-title").first()).toContainText("Send email to all");

  const allSendPromise = page.waitForResponse((response) =>
    response.url().includes(`/api/v1/elections/${closedElection.id}/send-mail-credentials`)
    && response.request().method() === "POST",
  );
  await modal.getByTestId("send-credentials-confirm").click();
  const allSendResponse = await allSendPromise;
  const allPayload = await allSendResponse.json() as { ok: boolean; recipient_count: number };
  expect(allPayload.ok).toBe(true);
  expect(allPayload.recipient_count).toBeGreaterThanOrEqual(2);

  // Emailing everyone runs in the background behind a progress dialog.
  await expectMailProgressToComplete(controls, CREDENTIAL_EMAILS_SENT);
  await expect(controls.locator("[role='status']")).toBeVisible();
});

// As an election operator, I can send a general email to eligible voters of a tallied election.
test("elections-email-tallied-send sends an email to one user and to all eligible voters of a tallied election without credential context", async ({ page }) => {
  const manager = resetState.actors.manager;
  const talliedElection = resetState.elections.detail_tallied_election;

  await loginViaForm(page, manager.username, manager.password);
  await page.goto(resetState.routes.tallied_detail);

  await expandEligibleVotersCard(page);

  const controls = page.locator("[data-election-credential-resend-vue-root]");

  // Tallied elections should show "Send email" labels (not "Send reminder").
  const singleButton = controls.getByTestId("send-reminder-single");
  const allButton = controls.getByTestId("send-reminder-all");
  await expect(singleButton).toContainText("Send email");
  await expect(allButton).toContainText("Send email to all");

  // --- Send to a single user ---
  const select = controls.locator("#resend-credential-username");
  await select.selectOption({ index: 1 });
  await expect(singleButton).toBeEnabled();
  await singleButton.click();

  const modal = controls.locator(".modal.d-block");
  await expect(modal).toBeVisible();
  await expect(modal.locator("> .modal-dialog .modal-title").first()).toContainText("Send email to");
  await expect(modal.locator("> .modal-dialog > .modal-content > .modal-body")).not.toContainText("unique voting credential");

  const singleSendPromise = page.waitForResponse((response) =>
    response.url().includes(`/api/v1/elections/${talliedElection.id}/send-mail-credentials`)
    && response.request().method() === "POST",
  );
  await modal.getByTestId("send-credentials-confirm").click();
  const singleSendResponse = await singleSendPromise;
  const singlePayload = await singleSendResponse.json() as { ok: boolean; recipient_count: number };
  expect(singlePayload.ok).toBe(true);
  expect(singlePayload.recipient_count).toBe(1);

  await expect(modal).not.toBeVisible();
  await expect(controls.locator("[role='status']")).toBeVisible();

  // --- Send to all ---
  await allButton.click();
  await expect(modal).toBeVisible();
  await expect(modal.locator("> .modal-dialog .modal-title").first()).toContainText("Send email to all");

  const allSendPromise = page.waitForResponse((response) =>
    response.url().includes(`/api/v1/elections/${talliedElection.id}/send-mail-credentials`)
    && response.request().method() === "POST",
  );
  await modal.getByTestId("send-credentials-confirm").click();
  const allSendResponse = await allSendPromise;
  const allPayload = await allSendResponse.json() as { ok: boolean; recipient_count: number };
  expect(allPayload.ok).toBe(true);
  expect(allPayload.recipient_count).toBeGreaterThanOrEqual(2);

  // Emailing everyone runs in the background behind a progress dialog.
  await expectMailProgressToComplete(controls, CREDENTIAL_EMAILS_SENT);
  await expect(controls.locator("[role='status']")).toBeVisible();
});