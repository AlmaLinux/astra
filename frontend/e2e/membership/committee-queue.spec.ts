import { type Locator, type Page } from "@playwright/test";
import { expect, test } from "../support/test";

import { loginViaForm } from "../support/auth";
import { expectKeyboardToggle, requestCard, requestsSection } from "../support/ui";

type MembershipRequestRow = {
  request_id: number;
  membership_type: {
    code: string;
  };
  target: {
    username?: string;
    full_name?: string;
    name?: string;
  };
};

type QueuePayload = {
  data: MembershipRequestRow[];
};

type CommitteeQueueData = {
  pendingRows: MembershipRequestRow[];
  onHoldRows: MembershipRequestRow[];
};

async function gotoCommitteeQueue(page: Page, suffix: string = ""): Promise<CommitteeQueueData> {
  const pendingResponsePromise = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/membership/requests/pending")
      && response.request().method() === "GET";
  });
  const onHoldResponsePromise = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/membership/requests/on-hold")
      && response.request().method() === "GET";
  });

  await page.goto(`/membership/requests/${suffix}`);
  await expect(page.locator("[data-membership-requests-root]")).toBeVisible();

  const [pendingResponse, onHoldResponse] = await Promise.all([pendingResponsePromise, onHoldResponsePromise]);
  const [pendingPayload, onHoldPayload] = await Promise.all([
    pendingResponse.json() as Promise<QueuePayload>,
    onHoldResponse.json() as Promise<QueuePayload>,
  ]);

  return {
    pendingRows: pendingPayload.data,
    onHoldRows: onHoldPayload.data,
  };
}

function requestIdLink(card: Locator, requestId: number): Locator {
  return card.getByRole("link", { name: `Request #${requestId}`, exact: true });
}

function rowTargetIdentifiers(row: MembershipRequestRow): string[] {
  return [row.target.username, row.target.full_name, row.target.name]
    .filter((value): value is string => Boolean(value))
    .map((value) => value.toLowerCase());
}

function findRequestId(rows: MembershipRequestRow[], username: string, membershipTypeCode: string): number {
  const normalizedUsername = username.toLowerCase();
  const row = rows.find((candidate) => {
    return candidate.membership_type.code === membershipTypeCode
      && rowTargetIdentifiers(candidate).includes(normalizedUsername);
  });
  if (!row) {
    throw new Error(`Unable to find request id for ${username}/${membershipTypeCode}.`);
  }
  return row.request_id;
}

function selectionCheckbox(section: Locator, requestId: number): Locator {
  return requestCard(section, requestId).getByRole("checkbox", { name: `Select request #${requestId}` });
}

async function expectCheckedCount(section: Locator, count: number): Promise<void> {
  await expect(section.locator('[data-membership-request] input[type="checkbox"][name="selected"]:checked')).toHaveCount(count);
}

async function openIgnore(card: Locator, requestId: number): Promise<void> {
  await card.getByRole("button", { name: `More actions for request #${requestId}` }).click();
  await card.getByRole("button", { name: "Ignore", exact: true }).click();
}

// As a committee operator, I can view separate pending and on-hold queues.
test("committee-queue-shell renders the queue shell with table-scoped selection and action controls", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");
  const queue = await gotoCommitteeQueue(page);

  const pending = requestsSection(page, "pending");
  const onHold = requestsSection(page, "on_hold");
  const pendingShellObserverId = findRequestId(queue.pendingRows, "regular02", "mirror");
  const onHoldShellObserverId = findRequestId(queue.onHoldRows, "regular03", "mirror");

  await expect(page.getByRole("heading", { name: /membership requests/i })).toBeVisible();
  await expect(pending.getByRole("heading", { name: /^Pending\s*\d+$/ })).toBeVisible();
  await expect(onHold.getByRole("heading", { name: /^On hold\s*\d+$/ })).toBeVisible();
  await expect(pending.getByLabel("Select all pending")).toBeVisible();
  await expect(onHold.getByLabel("Select all on hold")).toBeVisible();
  await expect(selectionCheckbox(pending, pendingShellObserverId)).toBeVisible();
  await expect(selectionCheckbox(onHold, onHoldShellObserverId)).toBeVisible();
  await expect(requestIdLink(pending, pendingShellObserverId)).toBeVisible();
  await expect(requestCard(pending, pendingShellObserverId).locator('a[href="/user/regular02/"]').first()).toBeVisible();
  await expect(requestIdLink(onHold, onHoldShellObserverId)).toBeVisible();
  await expect(requestCard(onHold, onHoldShellObserverId).locator('a[href="/user/regular03/"]').first()).toBeVisible();
  await expect(pending.getByText("Renewal", { exact: true }).first()).toBeVisible();
  await expect(requestCard(pending, pendingShellObserverId).getByRole("button", { name: `Approve request #${pendingShellObserverId}`, exact: true })).toBeVisible();
  await expect(requestCard(pending, pendingShellObserverId).getByRole("button", { name: `Ask for info on request #${pendingShellObserverId}`, exact: true })).toBeVisible();
  await expect(requestCard(onHold, onHoldShellObserverId).getByRole("button", { name: `Approve request #${onHoldShellObserverId}`, exact: true })).toBeVisible();
  await expect(requestCard(onHold, onHoldShellObserverId).getByRole("button", { name: /^Ask for info/ })).toHaveCount(0);
});

// As a committee operator on a phone, I can read the queue without sideways scrolling and reach Ignore by keyboard.
test("committee-queue-narrow fits a phone and offers ignore through a keyboard menu", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await loginViaForm(page, "regular01", "password");
  const queue = await gotoCommitteeQueue(page);
  const requestId = findRequestId(queue.pendingRows, "regular02", "mirror");
  const card = requestCard(requestsSection(page, "pending"), requestId);
  const noteTitle = card.getByRole("heading", { name: "Membership Committee Notes" });

  await expect(noteTitle).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0);
  expect(await noteTitle.evaluate((title) => title.scrollWidth - title.clientWidth)).toBeLessThanOrEqual(0);

  const toggle = card.getByRole("button", { name: `More actions for request #${requestId}` });
  const ignore = card.getByRole("button", { name: "Ignore", exact: true });
  await toggle.focus();
  await page.keyboard.press("Enter");
  await expect(ignore).toBeInViewport({ ratio: 1 });

  await page.keyboard.press("Escape");
  await expect(ignore).toBeHidden();
  await expect(toggle).toBeFocused();

  await page.keyboard.press("Enter");
  await page.keyboard.press("ArrowDown");
  await expect(ignore).toBeFocused();
  await page.keyboard.press("Enter");
  const modal = page.locator('.modal[aria-modal="true"]');
  await expect(modal.getByRole("heading", { name: /ignore mirror request/i })).toBeVisible();

  await page.keyboard.press("Escape");
  await expect(modal).toHaveCount(0);
  await expect(toggle).toBeFocused();

  await page.keyboard.press("Enter");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Tab");
  await expect(ignore).toBeHidden();
});

// As a committee operator using the keyboard, I can open and close a request's notes, and see where I am.
test("committee-queue-notes-keyboard opens and closes the notes with one press each", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");
  const queue = await gotoCommitteeQueue(page);
  const requestId = findRequestId(queue.pendingRows, "regular02", "mirror");
  const card = requestCard(requestsSection(page, "pending"), requestId);
  const notes = card.locator("[data-membership-notes-card]");
  const body = notes.locator(".card-body");
  // The notes card's first control in tab order.
  const control = notes.locator(".card-header[tabindex], .card-header button").first();

  await control.focus();
  for (const key of ["Enter", "Space"]) {
    await page.keyboard.press(key);
    await expect(body).toBeVisible();
    await page.keyboard.press(key);
    await expect(body).toHaveCount(0);
  }

  const toggle = notes.getByRole("button", { name: "Membership committee notes", exact: true });
  await expect(toggle).toBeFocused();
  await expect(toggle).toHaveCSS("outline-style", "solid");
  await expectKeyboardToggle(toggle);
  await notes.locator(".card-title").click();
  await expect(body).toBeVisible();
});

// As a committee operator, I can view separate pending and on-hold queues.
test("committee-pending-filter-renewals preserves on-hold pagination while filtering pending renewals", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");
  const queue = await gotoCommitteeQueue(page);

  const pending = requestsSection(page, "pending");
  const onHold = requestsSection(page, "on_hold");
  const renewalRequestId = findRequestId(queue.pendingRows, "regular04", "mirror");
  const nonRenewalRequestId = findRequestId(queue.pendingRows, "regular05", "mirror");
  const onHoldPageTwoResponse = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/membership/requests/on-hold")
      && new URL(response.url()).searchParams.get("page") === "2"
      && response.request().method() === "GET";
  });

  await onHold.getByRole("link", { name: "2", exact: true }).click();
  const onHoldPageTwoPayload = (await (await onHoldPageTwoResponse).json()) as QueuePayload;
  await expect(page).toHaveURL(/on_hold_page=2/);
  await expect(onHold.locator(".page-item.active").getByRole("link", { name: "2", exact: true })).toBeVisible();

  const filterResponse = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/membership/requests/pending") && response.url().includes("queue_filter=renewals");
  });

  await pending.getByLabel("Filter requests").selectOption("renewals");
  await filterResponse;

  await expect(page).toHaveURL(/filter=renewals/);
  await expect(page).toHaveURL(/on_hold_page=2/);
  await expect(requestCard(pending, renewalRequestId)).toBeVisible();
  await expect(requestCard(pending, nonRenewalRequestId)).toHaveCount(0);
  await expect(requestCard(pending, renewalRequestId).getByText("Renewal", { exact: true })).toBeVisible();
  await expect(onHold.locator(".page-item.active").getByRole("link", { name: "2", exact: true })).toBeVisible();
  await expect(onHold.locator("[data-membership-request]")).toHaveCount(onHoldPageTwoPayload.data.length);
  for (const row of onHoldPageTwoPayload.data) {
    await expect(requestCard(onHold, row.request_id)).toBeVisible();
  }

  const clearFilterResponse = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/membership/requests/pending")
      && response.url().includes("queue_filter=all")
      && response.request().method() === "GET";
  });
  await pending.getByLabel("Filter requests").selectOption("all");
  await clearFilterResponse;

  await expect(page).not.toHaveURL(/filter=renewals/);
  await expect(requestCard(pending, renewalRequestId)).toBeVisible();
  await expect(requestCard(pending, nonRenewalRequestId)).toBeVisible();
});

// As a committee operator, I can inspect request detail, compliance warnings, notes, contact action, and reopen ignored requests.
test("committee-request-detail covers compliance warning notes contact and reopen ignored", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");
  const queue = await gotoCommitteeQueue(page);

  const pending = requestsSection(page, "pending");
  const detailRequestId = findRequestId(queue.pendingRows, "regular06", "mirror");
  const complianceWarningText = /This user's declared country, .+ \([A-Z]{2}\), is on the list of embargoed countries\./;

  await requestIdLink(pending, detailRequestId).click();
  await expect(page.locator("[data-membership-request-detail-vue-root]")).toBeVisible();
  await expect(page.getByRole("heading", { name: `Membership Request #${detailRequestId}` })).toBeVisible();
  await expect(page.locator('a[href="/user/regular06/"]').first()).toBeVisible();
  await expect(page.getByRole("link", { name: "Contact", exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "Contact", exact: true })).toHaveAttribute("href", /email-tools\/send-mail/);
  await expect(page.getByRole("alert").filter({ hasText: "Compliance warning:" })).toContainText(complianceWarningText);

  // The detail page opens the notes card by default; the toggle collapses and re-expands it.
  const notesForm = page.locator(`[data-membership-notes-form="${detailRequestId}"]`);
  const notesToggle = page.locator(`[data-membership-notes-toggle="${detailRequestId}"]`);
  await expect(notesForm).toBeVisible();
  await notesToggle.click();
  await expect(notesForm).toHaveCount(0);
  await notesToggle.click();
  await expect(notesForm).toBeVisible();
  await expect(page.locator(`[data-membership-notes-messages="${detailRequestId}"]`)).toContainText(complianceWarningText);

  await page.locator(`[data-membership-notes-form="${detailRequestId}"] textarea[name="message"]`).fill(
    "Playwright committee detail note from the operator workflow coverage.",
  );
  await page.getByRole("button", { name: "Send note" }).click();
  await expect(page.getByText("Playwright committee detail note from the operator workflow coverage.")).toBeVisible();

  const noteTextarea = page.locator(`[data-membership-notes-form="${detailRequestId}"] textarea[name="message"]`);
  await noteTextarea.fill("Playwright committee detail note sent with Ctrl+Enter.");
  await noteTextarea.press("Control+Enter");
  await expect(page.getByText("Playwright committee detail note sent with Ctrl+Enter.")).toBeVisible();

  const ignoreResponse = page.waitForResponse((response) => {
    return response.url().includes(`/api/v1/membership/request/${detailRequestId}/ignore`)
      && response.request().method() === "POST";
  });
  await page.getByRole("button", { name: "Ignore", exact: true }).click();
  const modal = page.locator('.modal[aria-modal="true"]');
  await expect(modal).toBeVisible();
  await modal.getByRole("button", { name: "Ignore", exact: true }).click();
  await ignoreResponse;
  await expect(page.getByRole("button", { name: "Reopen", exact: true })).toBeVisible();

  const reopenResponse = page.waitForResponse((response) => {
    return response.url().includes(`/api/v1/membership/request/${detailRequestId}/reopen`)
      && response.request().method() === "POST";
  });
  await page.getByRole("button", { name: "Reopen", exact: true }).click();
  await reopenResponse;
  await expect(page.getByText(/^Pending$/)).toBeVisible();
});

// As a committee operator, I can open per-row actions for approve, reject, RFI, ignore, and approve-on-hold.
test("committee-pending-row-actions uses the canonical modal path and refreshes away the acted-on row", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");
  const queue = await gotoCommitteeQueue(page);

  const pending = requestsSection(page, "pending");
  const targetRequestId = findRequestId(queue.pendingRows, "regular06", "mirror");
  const targetCard = requestCard(pending, targetRequestId);
  const ignoreResponse = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/membership/request/")
      && response.url().endsWith("/ignore")
      && response.request().method() === "POST";
  });

  await openIgnore(targetCard, targetRequestId);

  const modal = page.locator('.modal[aria-modal="true"]');
  await expect(modal).toBeVisible();
  await expect(modal.getByRole("heading", { name: /ignore mirror request/i })).toBeVisible();
  await expect(modal.getByText(/Requested for/)).toContainText("regular06");
  await modal.getByRole("button", { name: "Ignore", exact: true }).click();

  await ignoreResponse;

  await expect(modal).toHaveCount(0);
  await expect(targetCard).toHaveCount(0);
  await expect(requestCard(pending, findRequestId(queue.pendingRows, "regular04", "mirror"))).toBeVisible();
});

// As a committee operator, I can perform bulk actions.
test("committee-pending-bulk-accept isolates pending selection and refreshes away only the selected rows", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");
  const queue = await gotoCommitteeQueue(page);

  const pending = requestsSection(page, "pending");
  const onHold = requestsSection(page, "on_hold");
  const filterResponse = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/membership/requests/pending") && response.url().includes("queue_filter=individuals");
  });

  await pending.getByLabel("Filter requests").selectOption("individuals");
  const filterPayload = (await (await filterResponse).json()) as QueuePayload;
  const pendingPrimaryId = findRequestId(filterPayload.data, "regular07", "individual");
  const pendingSecondaryId = findRequestId(filterPayload.data, "regular08", "individual");
  const pendingExtraId = findRequestId(filterPayload.data, "regular09", "individual");
  const onHoldPrimaryId = findRequestId(queue.onHoldRows, "regular10", "individual");
  const pendingShellObserverId = findRequestId(queue.pendingRows, "regular02", "mirror");
  const pendingRenewalId = findRequestId(queue.pendingRows, "regular04", "mirror");

  const applyButton = pending.getByRole("button", { name: "Apply", exact: true });
  await expect(applyButton).toBeDisabled();
  await expect(requestCard(pending, pendingPrimaryId)).toBeVisible();
  await expect(requestCard(pending, pendingSecondaryId)).toBeVisible();
  await expect(requestCard(pending, pendingExtraId)).toBeVisible();

  await selectionCheckbox(pending, pendingPrimaryId).check();
  await selectionCheckbox(pending, pendingSecondaryId).check();
  await selectionCheckbox(pending, pendingExtraId).check();
  await expectCheckedCount(pending, 3);
  await expectCheckedCount(onHold, 0);
  await expect(pending.getByText(/Selected:\s*3/)).toBeVisible();

  const bulkResponse = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/membership/requests/bulk") && response.request().method() === "POST";
  });

  await pending.locator('select[name="bulk_action"]').selectOption("accept");
  await applyButton.click();

  await bulkResponse;

  await expect(requestCard(pending, pendingPrimaryId)).toHaveCount(0);
  await expect(requestCard(pending, pendingSecondaryId)).toHaveCount(0);
  await expect(requestCard(pending, pendingExtraId)).toHaveCount(0);
  await expect(pending.getByText(/^Selected:/)).toHaveCount(0);

  const resetFilterResponse = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/membership/requests/pending") && response.url().includes("queue_filter=all");
  });
  await pending.getByLabel("Filter requests").selectOption("all");
  await resetFilterResponse;

  await expect(requestCard(pending, pendingShellObserverId)).toBeVisible();
  await expect(requestCard(pending, pendingRenewalId)).toBeVisible();
  await expect(requestCard(onHold, onHoldPrimaryId)).toBeVisible();
});

// As a committee operator, I can perform bulk actions.
test("committee-on-hold-bulk-approve reuses one justification for selected rows and refreshes only the on-hold queue", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");
  const queue = await gotoCommitteeQueue(page);

  const pending = requestsSection(page, "pending");
  const onHold = requestsSection(page, "on_hold");
  const pendingObserverId = findRequestId(queue.pendingRows, "regular02", "mirror");
  const selectedIds = [
    findRequestId(queue.onHoldRows, "regular10", "individual"),
    findRequestId(queue.onHoldRows, "regular02", "individual"),
    findRequestId(queue.onHoldRows, "regular04", "individual"),
  ];

  await selectionCheckbox(pending, pendingObserverId).check();

  for (const requestId of selectedIds) {
    await selectionCheckbox(onHold, requestId).check();
  }

  await expectCheckedCount(pending, 1);
  await expectCheckedCount(onHold, 3);
  await expect(pending.getByText(/Selected:\s*1/)).toBeVisible();
  await expect(onHold.getByText(/Selected:\s*3/)).toBeVisible();

  await onHold.locator('select[name="bulk_action"]').selectOption("accept");
  await onHold.getByRole("button", { name: "Apply", exact: true }).click();

  const modal = page.locator('.modal[aria-modal="true"]');
  await expect(modal).toBeVisible();
  await expect(modal.getByRole("heading", { name: /approve 3 selected requests/i })).toBeVisible();
  await expect(modal.locator(".modal-body")).toContainText("3 selected requests");

  const justification = "Wave 2 committee override justification for selected on-hold requests.";
  await modal.locator("#membership-request-action-text").fill(justification);

  const bulkResponse = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/membership/requests/bulk")
      && response.request().method() === "POST";
  });

  await modal.getByRole("button", { name: "Approve", exact: true }).click();

  expect((await bulkResponse).ok()).toBe(true);

  await expect(modal).toHaveCount(0);
  for (const requestId of selectedIds) {
    await expect(requestCard(onHold, requestId)).toHaveCount(0);
  }
  await expect(requestCard(onHold, findRequestId(queue.onHoldRows, "regular03", "mirror"))).toBeVisible();
});

// As a committee operator, I can open per-row actions for approve, reject, RFI, ignore, and approve-on-hold.
test("committee-row-actions execute approve reject rfi and on-hold approve through their canonical modal paths", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");
  const queue = await gotoCommitteeQueue(page);

  const pending = requestsSection(page, "pending");
  const onHold = requestsSection(page, "on_hold");
  const approveRequestId = findRequestId(queue.pendingRows, "regular11", "mirror");
  const rejectRequestId = findRequestId(queue.pendingRows, "regular12", "mirror");
  const rfiRequestId = findRequestId(queue.pendingRows, "regular13", "mirror");
  const onHoldApproveRequestId = findRequestId(queue.onHoldRows, "regular14", "mirror");

  const approveResponse = page.waitForResponse((response) => {
    return response.url().includes(`/api/v1/membership/request/${approveRequestId}/approve`)
      && response.request().method() === "POST";
  });
  await requestCard(pending, approveRequestId).getByRole("button", { name: `Approve request #${approveRequestId}`, exact: true }).click();
  let modal = page.locator('.modal[aria-modal="true"]');
  await expect(modal).toBeVisible();
  await modal.getByRole("button", { name: "Approve", exact: true }).click();
  await approveResponse;
  await expect(requestCard(pending, approveRequestId)).toHaveCount(0);

  const rejectResponse = page.waitForResponse((response) => {
    return response.url().includes(`/api/v1/membership/request/${rejectRequestId}/reject`)
      && response.request().method() === "POST";
  });
  await requestCard(pending, rejectRequestId).getByRole("button", { name: `Reject request #${rejectRequestId}`, exact: true }).click();
  modal = page.locator('.modal[aria-modal="true"]');
  await expect(modal).toBeVisible();
  await modal.getByRole("button", { name: "Reject", exact: true }).click();
  await rejectResponse;
  await expect(requestCard(pending, rejectRequestId)).toHaveCount(0);

  const rfiResponse = page.waitForResponse((response) => {
    return response.url().includes(`/api/v1/membership/request/${rfiRequestId}/rfi`)
      && response.request().method() === "POST";
  });
  await requestCard(pending, rfiRequestId).getByRole("button", { name: `Ask for info on request #${rfiRequestId}`, exact: true }).click();
  modal = page.locator('.modal[aria-modal="true"]');
  await expect(modal).toBeVisible();
  await modal.locator("#membership-request-action-text").fill("Need one more operator detail before approval.");
  await modal.getByRole("button", { name: "Send question", exact: true }).click();
  await rfiResponse;
  await expect(requestCard(pending, rfiRequestId)).toHaveCount(0);

  const onHoldApproveResponse = page.waitForResponse((response) => {
    return response.url().includes(`/api/v1/membership/request/${onHoldApproveRequestId}/approve-on-hold`)
      && response.request().method() === "POST";
  });
  await requestCard(onHold, onHoldApproveRequestId).getByRole("button", { name: `Approve request #${onHoldApproveRequestId}`, exact: true }).click();
  modal = page.locator('.modal[aria-modal="true"]');
  await expect(modal).toBeVisible();
  await modal.locator("#membership-request-action-text").fill("Committee override approved after clarification.");
  await modal.getByRole("button", { name: "Approve", exact: true }).click();
  await onHoldApproveResponse;
  await expect(modal).toHaveCount(0);
});

// As a committee operator, I can approve, reject, or request information with a custom email written in Send Mail.
test("committee-custom-email-actions hand approve reject and rfi off to Send Mail with the usual template", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");

  const cases = [
    {
      username: "regular19",
      rowButton: "Approve request",
      customButton: "Approve with custom email",
      template: "membership-request-approved-mirror",
      notice: "This request has already been approved. No email has been sent yet.",
    },
    {
      username: "regular20",
      rowButton: "Reject request",
      customButton: "Reject with custom email",
      message: "The mirror could not be reached during review.",
      template: "membership-request-rejected",
      notice: "This request has already been rejected. No email has been sent yet.",
    },
    {
      username: "regular21",
      rowButton: "Ask for info on request",
      customButton: "Send question with custom email",
      message: "Please share the rsync endpoint for your mirror.",
      template: "membership-request-rfi",
      notice: "This request has already been placed on hold. No email has been sent yet.",
    },
  ];

  for (const action of cases) {
    const queue = await gotoCommitteeQueue(page);
    const requestId = findRequestId(queue.pendingRows, action.username, "mirror");
    await requestCard(requestsSection(page, "pending"), requestId).getByRole("button", { name: `${action.rowButton} #${requestId}`, exact: true }).click();

    const modal = page.locator('.modal[aria-modal="true"]');
    await expect(modal).toBeVisible();
    if (action.message) {
      await modal.locator("#membership-request-action-text").fill(action.message);
    }
    await modal.getByRole("button", { name: action.customButton, exact: true }).click();

    // The action is applied without the standard email, and Send Mail opens with that email's template.
    await page.waitForURL(/\/email-tools\/send-mail\/\?/);
    await expect(page.locator("[data-send-mail-root]")).toBeVisible();
    await expect(page.getByRole("alert").filter({ hasText: action.notice })).toBeVisible();
    await expect(page.locator('select[name="email_template_id"] option:checked')).toHaveText(action.template);
  }
});
