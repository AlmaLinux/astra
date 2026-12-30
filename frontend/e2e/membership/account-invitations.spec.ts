import { type Locator, type Page, type Response } from "@playwright/test";
import { expect, test } from "../support/test";

import { loginViaForm } from "../support/auth";
import { expectNoSidewaysScroll, selectableRow, selectionCheckbox } from "../support/ui";

type InvitationRow = {
  invitation_id: number;
  email: string;
  full_name: string;
  note: string;
  organization_id?: number;
  organization_name?: string;
  invited_by_username: string;
  invited_at: string | null;
  send_count: number;
  last_sent_at: string | null;
  status: "pending" | "accepted" | "dismissed";
  accepted_at?: string;
  accepted_username?: string;
  freeipa_matched_usernames?: string[];
};

type InvitationPayload = {
  data: InvitationRow[];
};

type InvitationTables = {
  pendingRows: InvitationRow[];
  acceptedRows: InvitationRow[];
};

const invitationEmails = {
  pendingShellObserver: "wave3+pending-shell-observer@membership-invitations.invalid",
  acceptedShellObserver: "regular02@example.test",
  pendingRefreshAcceptance: "regular06@example.test",
  pendingRowResend: "wave3+pending-row-resend@membership-invitations.invalid",
  pendingRowDismiss: "wave3+pending-row-dismiss@membership-invitations.invalid",
  pendingBulkResendPrimary: "wave3+pending-bulk-resend-primary@membership-invitations.invalid",
  pendingBulkResendSecondary: "wave3+pending-bulk-resend-secondary@membership-invitations.invalid",
  pendingBulkResendExtra: "wave3+pending-bulk-resend-extra@membership-invitations.invalid",
  acceptedBulkDismissPrimary: "regular03@example.test",
  acceptedBulkDismissSecondary: "regular04@example.test",
  acceptedBulkDismissExtra: "regular05@example.test",
  acceptedMultiMatchInspection: "regular06+multimatch@example.test",
} as const;

const SENT_DATE = /^[A-Z][a-z]{2} \d{1,2}, \d{4}$/;

// Both tabs' lists are loaded, whichever is shown.
async function gotoAccountInvitations(page: Page, tab: "waiting" | "accepted" = "waiting"): Promise<InvitationTables> {
  const pendingResponsePromise = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/membership/invitations/pending/detail")
      && response.request().method() === "GET";
  });
  const acceptedResponsePromise = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/membership/invitations/accepted/detail")
      && response.request().method() === "GET";
  });

  await page.goto(`/membership/account-invitations/${tab === "accepted" ? "?tab=accepted" : ""}`);
  await expect(page.locator("[data-account-invitations-root]")).toBeVisible();

  const [pendingResponse, acceptedResponse] = await Promise.all([pendingResponsePromise, acceptedResponsePromise]);
  const [pendingPayload, acceptedPayload] = await Promise.all([
    pendingResponse.json() as Promise<InvitationPayload>,
    acceptedResponse.json() as Promise<InvitationPayload>,
  ]);

  return {
    pendingRows: pendingPayload.data,
    acceptedRows: acceptedPayload.data,
  };
}

function invitationsCard(page: Page): Locator {
  return page.locator("[data-account-invitations-root] .card");
}

// The green line; its words are also read out from a live region outside the page's main part.
function confirmationLine(page: Page): Locator {
  return page.locator("#main [role=status] > .alert-success");
}

function tabLink(page: Page, label: "Waiting" | "Accepted"): Locator {
  return invitationsCard(page).locator(".nav-tabs").getByRole("link", { name: new RegExp(`^${label} \\d+$`) });
}

function findInvitationId(rows: InvitationRow[], email: string): number {
  const row = rows.find((candidate) => candidate.email === email);
  if (!row) {
    throw new Error(`Unable to find invitation id for ${email}.`);
  }
  return row.invitation_id;
}

async function latestInvitationRows(response: Response): Promise<InvitationRow[]> {
  const payload = (await response.json()) as InvitationPayload;
  return payload.data;
}

// As a membership operator, I can see who is waiting and who has accepted, on two tabs that have their own pages, and search them.
test("invitations-list-shell renders the waiting and accepted tabs with search and pagination", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");
  const tables = await gotoAccountInvitations(page);

  const card = invitationsCard(page);
  const pendingObserverId = findInvitationId(tables.pendingRows, invitationEmails.pendingShellObserver);
  const acceptedObserverId = findInvitationId(tables.acceptedRows, invitationEmails.acceptedShellObserver);
  const pendingObserver = tables.pendingRows.find((row) => row.invitation_id === pendingObserverId);
  const acceptedObserver = tables.acceptedRows.find((row) => row.invitation_id === acceptedObserverId);
  const pendingNoOrgId = findInvitationId(tables.pendingRows, invitationEmails.pendingRefreshAcceptance);

  if (!pendingObserver?.organization_id || !acceptedObserver?.organization_id) {
    throw new Error("Expected organization-linked shell rows in invitation reset payload.");
  }

  await expect(page.getByRole("heading", { name: "Account invitations", exact: true })).toBeVisible();
  await expect(tabLink(page, "Waiting")).toHaveAttribute("aria-current", "page");
  await expect(card.locator('input[aria-label="Select all waiting invitations"]')).toBeVisible();
  await expect(selectableRow(card, pendingObserverId)).toBeVisible();
  await expect(selectableRow(card, pendingObserverId).getByRole("link", { name: "Wave 7 Pending Invitation Org", exact: true })).toHaveAttribute(
    "href",
    `/organization/${pendingObserver.organization_id}/`,
  );
  await expect(selectableRow(card, pendingNoOrgId).locator("td").nth(2).getByText("-", { exact: true })).toBeVisible();
  await expect(card.getByRole("link", { name: "2", exact: true })).toBeVisible();

  await tabLink(page, "Accepted").click();
  await expect(page).toHaveURL(/\?tab=accepted$/);
  await expect(selectableRow(card, acceptedObserverId).getByRole("link", { name: "regular02", exact: true })).toBeVisible();
  await expect(selectableRow(card, acceptedObserverId).getByRole("link", { name: "Wave 7 Accepted Invitation Org", exact: true })).toHaveAttribute(
    "href",
    `/organization/${acceptedObserver.organization_id}/`,
  );
  await expect(card.getByRole("link", { name: "2", exact: true })).toBeVisible();

  await tabLink(page, "Waiting").click();
  await card.getByLabel("Search name, email or note", { exact: true }).fill("pending-shell-observer");
  await card.getByTitle("Search invitations").click();
  await expect(page).toHaveURL(/\?q=pending-shell-observer$/);
  await expect(card.locator("tbody tr")).toHaveCount(1);
  await expect(selectableRow(card, pendingObserverId)).toBeVisible();
  await expect(tabLink(page, "Accepted")).toHaveText(/Accepted\s*0/);
});

// As a membership operator, I can resend a waiting invitation, and dismiss one after being told what that does.
test("invitations-pending-row-actions uses canonical resend and dismiss endpoints with refreshed row state", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");
  const tables = await gotoAccountInvitations(page);

  const card = invitationsCard(page);
  const resendId = findInvitationId(tables.pendingRows, invitationEmails.pendingRowResend);
  const dismissId = findInvitationId(tables.pendingRows, invitationEmails.pendingRowDismiss);
  const resendRow = selectableRow(card, resendId);
  const dismissRow = selectableRow(card, dismissId);

  await expect(resendRow.locator("[data-sent]")).toHaveText("Not sent");

  const resendRequest = page.waitForResponse((response) => {
    return response.url().includes(`/api/v1/membership/invitations/${resendId}/resend`)
      && response.request().method() === "POST";
  });
  const resendRefresh = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/membership/invitations/pending/detail")
      && response.request().method() === "GET";
  });

  await resendRow.getByRole("button", { name: "Resend", exact: true }).click();

  await resendRequest;
  await latestInvitationRows(await resendRefresh);

  await expect(confirmationLine(page)).toHaveText(`Invitation resent to ${invitationEmails.pendingRowResend}`);
  await expect(confirmationLine(page)).toBeInViewport();
  await expect(resendRow.locator("[data-sent]")).toHaveText(SENT_DATE);

  const dialog = page.getByRole("dialog", { name: "Dismiss the invitation for Pending Row Dismiss?" });
  await dismissRow.getByRole("button", { name: "Dismiss...", exact: true }).click();
  await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await expect(dismissRow).toBeVisible();

  const dismissRequest = page.waitForResponse((response) => {
    return response.url().includes(`/api/v1/membership/invitations/${dismissId}/dismiss`)
      && response.request().method() === "POST";
  });

  await dismissRow.getByRole("button", { name: "Dismiss...", exact: true }).click();
  await expect(dialog).toContainText("It leaves this list and can't be resent.");
  await dialog.getByRole("button", { name: "Dismiss", exact: true }).click();
  await dismissRequest;

  // Above the card, where it takes the focus: the pressed button went with its row.
  await expect(confirmationLine(page)).toHaveText("Invitation for Pending Row Dismiss dismissed.");
  await expect(confirmationLine(page)).toBeFocused();
  await expect(dismissRow).toHaveCount(0);
  await expect(resendRow).toBeVisible();
});

// As a membership operator, I can resend the waiting invitations I select, and no others.
test("invitations-pending-bulk-resend keeps the selection on the shown tab and resends only selected rows", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");
  const tables = await gotoAccountInvitations(page);

  const card = invitationsCard(page);
  const primaryId = findInvitationId(tables.pendingRows, invitationEmails.pendingBulkResendPrimary);
  const secondaryId = findInvitationId(tables.pendingRows, invitationEmails.pendingBulkResendSecondary);
  const extraId = findInvitationId(tables.pendingRows, invitationEmails.pendingBulkResendExtra);

  const applyButton = card.getByRole("button", { name: "Apply", exact: true });
  await expect(applyButton).toBeDisabled();

  await selectionCheckbox(card, primaryId).check();
  await selectionCheckbox(card, secondaryId).check();

  await expect(card.getByText(/Selected:\s*2/)).toBeVisible();

  const bulkRequest = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/membership/invitations/bulk")
      && response.request().method() === "POST";
  });
  const pendingRefresh = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/membership/invitations/pending/detail")
      && response.request().method() === "GET";
  });

  await card.locator('select[name="bulk_action"]').selectOption("resend");
  await applyButton.click();

  await bulkRequest;
  await latestInvitationRows(await pendingRefresh);

  // Resending runs in the background behind a progress dialog.
  const counts = page.locator("[data-mail-progress-counts]");
  await expect(counts).toContainText(/\d+ of 2 invitations? queued/);
  const continueButton = page.locator("[data-mail-progress-continue]");
  await expect(continueButton).toBeEnabled({ timeout: 120_000 });
  await continueButton.click();
  await expect(confirmationLine(page)).toContainText("Queued 2 invitations for resending");
  await expect(selectableRow(card, primaryId).locator("[data-sent]")).toHaveText(SENT_DATE);
  await expect(selectableRow(card, secondaryId).locator("[data-sent]")).toHaveText(SENT_DATE);
  await expect(selectableRow(card, extraId).locator("[data-sent]")).toHaveText("Not sent");
});

// As a membership operator, I can dismiss the accepted invitations I select, after being asked.
test("invitations-accepted-bulk-dismiss asks, then dismisses only the selected accepted rows", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");
  const tables = await gotoAccountInvitations(page, "accepted");

  const card = invitationsCard(page);
  const primaryId = findInvitationId(tables.acceptedRows, invitationEmails.acceptedBulkDismissPrimary);
  const secondaryId = findInvitationId(tables.acceptedRows, invitationEmails.acceptedBulkDismissSecondary);
  const extraId = findInvitationId(tables.acceptedRows, invitationEmails.acceptedBulkDismissExtra);
  const pendingObserverId = findInvitationId(tables.pendingRows, invitationEmails.pendingShellObserver);

  const applyButton = card.getByRole("button", { name: "Apply", exact: true });
  await expect(applyButton).toBeDisabled();

  await selectionCheckbox(card, primaryId).check();
  await selectionCheckbox(card, secondaryId).check();

  await expect(card.getByText(/Selected:\s*2/)).toBeVisible();

  const bulkRequest = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/membership/invitations/bulk")
      && response.request().method() === "POST";
  });

  await card.locator('select[name="bulk_action"]').selectOption("dismiss");
  await applyButton.click();
  const dialog = page.getByRole("dialog", { name: "Dismiss 2 invitations?" });
  await dialog.getByRole("button", { name: "Dismiss", exact: true }).click();
  await bulkRequest;

  await expect(confirmationLine(page)).toHaveText("2 invitations dismissed.");
  await expect(selectableRow(card, primaryId)).toHaveCount(0);
  await expect(selectableRow(card, secondaryId)).toHaveCount(0);
  await expect(selectableRow(card, extraId)).toBeVisible();

  await tabLink(page, "Waiting").click();
  await expect(selectableRow(card, pendingObserverId)).toBeVisible();
});

// As a membership operator, I can check for new accounts and find a matched invitation on the accepted tab.
test("invitations-refresh-now moves a matched waiting invitation to accepted", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");
  const tables = await gotoAccountInvitations(page);

  const card = invitationsCard(page);
  const refreshInvitationId = findInvitationId(tables.pendingRows, invitationEmails.pendingRefreshAcceptance);

  await expect(selectableRow(card, refreshInvitationId)).toBeVisible();

  const refreshResponse = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/membership/invitations/refresh")
      && response.request().method() === "POST";
  });

  await page.getByRole("button", { name: "Check for new accounts", exact: true }).click();
  await refreshResponse;
  await expect(confirmationLine(page)).toHaveText(/Checked \d+ waiting and \d+ accepted invitations/);
  await expect(selectableRow(card, refreshInvitationId)).toHaveCount(0);

  await tabLink(page, "Accepted").click();
  await expect(selectableRow(card, refreshInvitationId)).toBeVisible();
});

// As a membership operator, I can see which account accepted an invitation and which others share its address.
test("invitations-accepted-inspection shows accepted username and multi-match details", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");
  const tables = await gotoAccountInvitations(page, "accepted");

  const inspectionId = findInvitationId(tables.acceptedRows, invitationEmails.acceptedMultiMatchInspection);
  const inspectionRow = selectableRow(invitationsCard(page), inspectionId);

  await expect(inspectionRow).toContainText("Account regular06");
  await expect(inspectionRow).toContainText("Also matches regular16");
  await expect(inspectionRow.getByRole("link", { name: "regular06", exact: true })).toBeVisible();
  await expect(inspectionRow.getByRole("link", { name: "regular16", exact: true })).toBeVisible();
});

// As a membership operator on a phone, I can read each invitation as a block and select them all.
test("invitations-phone shows each row as a block without sideways scrolling", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await loginViaForm(page, "regular01", "password");
  await gotoAccountInvitations(page);

  const card = invitationsCard(page);
  const rows = card.locator("tbody tr");
  await expect(rows.first()).toBeVisible();
  await expectNoSidewaysScroll(page);

  // The cells stand under each other, and the table is still one for screen readers.
  const person = (await rows.first().getByRole("cell").nth(1).boundingBox())!;
  const organization = (await rows.first().getByRole("cell").nth(2).boundingBox())!;
  expect(organization.y).toBeGreaterThanOrEqual(person.y + person.height);
  await expect(card.getByRole("columnheader", { name: "Person" })).toBeAttached();

  await card.getByText("Select all", { exact: true }).click();
  await expect(card.locator('tbody input[name="selected"]:checked')).toHaveCount(await rows.count());
  await selectionCheckbox(card, Number(await rows.first().locator('input[name="selected"]').inputValue())).uncheck();
  await expect(card.getByText(`Selected: ${(await rows.count()) - 1}`)).toBeVisible();
});

// As a membership operator, I can upload a CSV of invitations and preview the parsed results before sending anything.
// As a membership operator, I can send invitations from preview only after reviewing the modal confirmation and template choice.
test("invitations-upload-preview-and-send uses the real CSV workflow and confirmation modal", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");

  await page.goto("/membership/account-invitations/upload/");
  await expect(page.getByRole("heading", { name: "Upload account invitations", exact: true })).toBeVisible();

  const fileInput = page.locator('input[type="file"]');
  await fileInput.setInputFiles({
    name: "contacts.csv",
    mimeType: "text/csv",
    buffer: Buffer.from("name,phone\nWave Seven Operator,555\n", "utf-8"),
  });
  await page.getByRole("button", { name: "Preview invitations", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText('This file has no "email" column. Found: name, phone.');
  await expect(page.getByRole("button", { name: "Send invitations", exact: true })).toHaveCount(0);

  const chooser = page.waitForEvent("filechooser");
  await page.getByRole("button", { name: "Choose another file", exact: true }).click();
  const uniqueEmail = `wave7+upload-${Date.now()}@membership-invitations.invalid`;
  await (await chooser).setFiles({
    name: "invitations.csv",
    mimeType: "text/csv",
    buffer: Buffer.from(`email,full_name,note\n${uniqueEmail},Wave Seven Operator,Uploaded from Playwright\n`, "utf-8"),
  });
  const uploadResponse = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/membership/invitations/upload") && response.request().method() === "POST";
  });
  await page.getByRole("button", { name: "Preview invitations", exact: true }).click();
  await uploadResponse;

  const main = page.locator("#main");
  await expect(main.getByRole("button", { name: "Upload another CSV", exact: true })).toBeVisible();
  await expect(main.getByText(uniqueEmail, { exact: true })).toBeVisible();
  await expect(main.getByText("New:", { exact: false })).toBeVisible();
  await expect(main.getByText("Resend:", { exact: false })).toBeVisible();
  await expect(main.getByText("Existing:", { exact: false })).toBeVisible();
  await expect(main.getByText("Invalid:", { exact: false })).toBeVisible();
  await expect(main.getByText("Duplicates:", { exact: false })).toBeVisible();
  await expect(main.getByText("New invite", { exact: true })).toBeVisible();

  await main.getByRole("button", { name: "Send invitations", exact: true }).click();
  const modal = page.getByRole("dialog");
  await expect(modal).toBeVisible();
  await expect(modal.getByText("This will queue 1 emails.", { exact: false })).toBeVisible();
  await expect(modal.getByLabel("Email template", { exact: true })).toBeVisible();

  const sendResponse = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/membership/invitations/send") && response.request().method() === "POST";
  });
  await modal.getByRole("button", { name: "Confirm and send", exact: true }).click();
  await sendResponse;
  await expect(modal).toHaveCount(0);
  await expect(main.getByText("Queued 1 invitation.", { exact: true })).toBeVisible();
  // The preview was consumed, so the page is back at the upload form.
  await expect(main.getByRole("button", { name: "Preview invitations", exact: true })).toBeVisible();

  const tables = await gotoAccountInvitations(page);
  const invitationId = findInvitationId(tables.pendingRows, uniqueEmail);
  await expect(selectableRow(invitationsCard(page), invitationId)).toBeVisible();
});
