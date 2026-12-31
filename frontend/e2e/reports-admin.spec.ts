/// <reference types="node" />

import { type Page } from "@playwright/test";
import { expect, test } from "./support/test";

import { loginViaForm, logoutViaForm } from "./support/auth";
import { expectAccessible } from "./support/axe";
import { cardByHeading, ensureMembershipManagementOpen, expectNoSidewaysScroll } from "./support/ui";

/** Every part of the statistics page has its figures. */
async function expectStatisticsLoaded(page: Page): Promise<void> {
  // The accounts are read from the directory, which takes a while right after a restart.
  await expect(page.locator(".stats-step").first()).toBeVisible({ timeout: 30_000 });
  await expect(page.locator("[data-membership-stats-root] canvas")).toHaveCount(4);
  await expect(page.getByText("Loading...", { exact: true })).toHaveCount(0);
}

async function uploadAndPreviewIfNeeded(page: Page): Promise<void> {
  const button = page.getByRole("button", { name: "Upload and Preview", exact: true });
  if (await button.isVisible()) {
    await button.click();
  }
}

// As a membership viewer/operator, I can use the audit log route as a searchable report surface.
// As a membership viewer/operator, I can use the Sponsors report as both a lookup and export surface.
// As a membership viewer/operator, I can use the Statistics page filters and cards to inspect membership health.
test("reports-admin-audit-sponsors-stats", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");
  await ensureMembershipManagementOpen(page);
  await page.getByRole("link", { name: /Audit Log/ }).click();

  await expect(page).toHaveURL(/\/membership\/log\/?$/);
  await expect(page.locator("[data-membership-audit-log-root]")).toBeVisible();
  await expect(page.getByText("Loading membership audit log...")).toHaveCount(0);
  await expect(page.getByText("No audit log entries.")).toHaveCount(0);

  await page.getByLabel("Search name, username or organization", { exact: true }).fill("regular0");
  await page.getByTitle("Search audit log").click();
  await expect(page).toHaveURL(/q=regular0/);
  await expect(page.getByText(/Request #\d+/).first()).toBeVisible();
  const responseSummary = page.getByText("Request responses").first();
  await expect(responseSummary).toBeVisible();

  await ensureMembershipManagementOpen(page);
  await page.getByRole("link", { name: /Sponsors/ }).click();

  await expect(page).toHaveURL(/\/membership\/sponsors\/?$/);
  await expect(page.locator("[data-membership-sponsors-root]")).toBeVisible();
  await expect(page.getByRole("button", { name: "Copy", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "CSV", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Print", exact: true })).toBeVisible();
  await page.getByLabel("Search sponsors", { exact: true }).fill("org");
  await page.getByTitle("Search sponsors").click();
  await expect(page).toHaveURL(/q=org/i);
  await page.locator("[data-colvis-toggle]").click();
  await expect(page.getByLabel("Expires", { exact: true })).toBeVisible();

  await ensureMembershipManagementOpen(page);
  await page.getByRole("link", { name: /Statistics/ }).click();

  await expect(page).toHaveURL(/\/membership\/stats\/?$/);
  await expectStatisticsLoaded(page);
  await expect(page.getByRole("link", { name: "Open the requests", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Last 90 days", exact: true }).click();
  await expect(page.getByRole("button", { name: "Last 90 days", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(page).toHaveURL(/\?days=90$/);
  await expect(page.getByRole("img", { name: /^Members per week/ })).toBeVisible();
});

// As a committee member, I can choose the dates the statistics cover, and send or reload that page.
test("reports-admin-stats-custom-period", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");
  await page.goto("/membership/stats/");
  await expectStatisticsLoaded(page);
  const day = (ago: number): string => new Date(Date.now() - ago * 86_400_000).toISOString().slice(0, 10);
  const custom = page.getByRole("button", { name: "Custom", exact: true });
  const picker = page.getByRole("dialog");

  // A click on a chart or a row beside the picker closes it and leaves the focus on its button.
  for (const beside of [page.locator(".stats-chart .stats-hit").last(), page.locator(".stats-country").first()]) {
    await custom.click();
    await expect(picker).toBeVisible();
    await beside.click();
    await expect(picker).toHaveCount(0);
    await expect(custom).toBeFocused();
  }

  await custom.click();
  await picker.getByLabel("From").fill(day(20));
  await picker.getByLabel("To").fill(day(1));
  const monthly = await page.getByRole("img", { name: /^Members per month/ }).getAttribute("aria-label");
  await picker.getByRole("button", { name: "Apply", exact: true }).click();

  await expect(page).toHaveURL(new RegExp(`\\?from=${day(20)}&to=${day(1)}$`));
  const members = page.getByRole("img", { name: /^Members per day/ });
  await expect(members).not.toHaveAttribute("aria-label", monthly!);
  const chosen = page.getByRole("button", { name: / to \w{3} \d+, \d{4}$/ });
  await expect(chosen).toHaveAttribute("aria-pressed", "true");
  const label = await chosen.innerText();

  await page.reload();
  await expect(members).toBeVisible();
  await expect(chosen).toHaveText(label);

  await page.goBack();
  await expect(page).toHaveURL(/\/membership\/stats\/$/);
  await expect(page.getByRole("button", { name: "Last 12 months", exact: true })).toHaveAttribute("aria-pressed", "true");
});

// As a committee member, I can point at a column or a country and read its figures.
test("reports-admin-stats-tips", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");
  await page.goto("/membership/stats/");
  await expectStatisticsLoaded(page);
  const tip = page.locator(".stats-tip");

  const renewals = cardByHeading(page, "Renewals by month").locator(".stats-hit");
  await renewals.nth(5).hover();
  await expect(tip).toContainText(/\d{4}\s*[\d,]+ memberships? ends?/);

  // Along the columns to the window's edge, and back: no tip is cut off.
  const columns = await renewals.count();
  for (const index of [...Array(columns).keys(), ...[...Array(columns).keys()].reverse()]) {
    await renewals.nth(index).hover();
    await expect(tip).toBeInViewport({ ratio: 1 });
  }

  await cardByHeading(page, "Country of residence").locator(".stats-country").first().hover();
  await expect(tip).toHaveCount(1);
  await expect(tip).toContainText(/[\d,]+ of [\d,]+ members?, \d+%/);

  await page.keyboard.press("Escape");
  await expect(tip).toHaveCount(0);
});

// As a committee member, I can use the statistics on any screen and with any way of reading them.
test("reports-admin-stats-widths-and-accessibility", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");
  await page.goto("/membership/stats/");
  await expectStatisticsLoaded(page);
  await expectAccessible(page);

  await page.getByRole("button", { name: "Custom", exact: true }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await expectAccessible(page);
  await page.keyboard.press("Escape");

  for (const view of ["charts", "tables"] as const) {
    if (view === "tables") {
      const toTable = page.getByRole("button", { name: "Show as table", exact: true });
      await expect(toTable).toHaveCount(4);
      while (await toTable.count()) {
        await toTable.first().click();
      }
      await expectAccessible(page);
    }
    for (const width of [390, 768, 1024, 1280]) {
      await page.setViewportSize({ width, height: 900 });
      // Charts redraw to their new room a frame later.
      await expect(async () => expectNoSidewaysScroll(page)).toPass({ timeout: 5_000 });
    }
  }
});

// As a committee member on a phone, I can read the audit log and the sponsors without scrolling sideways.
test("reports-admin-phone shows audit log and sponsor rows as blocks", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await loginViaForm(page, "regular01", "password");
  const rows = page.locator("tbody tr");

  await page.goto("/membership/log/");
  await expect(rows.first().getByRole("cell").nth(1)).toBeVisible();
  await expectNoSidewaysScroll(page);
  // The action leads the block, though the date's column comes first in the table.
  const date = (await rows.first().getByRole("cell").first().boundingBox())!;
  const action = (await rows.first().getByRole("cell").last().boundingBox())!;
  const actor = (await rows.first().getByRole("cell").nth(1).boundingBox())!;
  expect(action.x).toBeLessThan(date.x);
  // Whom it concerns, then who did it.
  const target = (await rows.first().getByRole("cell").nth(2).boundingBox())!;
  expect(target.y).toBeGreaterThanOrEqual(action.y + action.height);
  expect(actor.y).toBeGreaterThanOrEqual(target.y + target.height);
  // Opened request responses get the whole width of the block.
  const responses = page.locator("tbody details").first();
  await responses.locator("summary").click();
  expect((await responses.boundingBox())!.width).toBeGreaterThan(250);

  await page.goto("/membership/sponsors/");
  const expires = rows.first().locator('td[data-stack-label="Expires"]');
  await expect(expires).toBeVisible();
  await expectNoSidewaysScroll(page);
  const organization = rows.first().getByRole("cell").first();
  expect((await expires.boundingBox())!.y).toBeLessThan((await organization.boundingBox())!.y);
  // Every line of the block starts at the same edge and shows the row's stripe behind it.
  expect((await organization.getByRole("link").boundingBox())!.x).toBe((await expires.boundingBox())!.x);
  await expect(organization).toHaveCSS("background-color", "rgba(0, 0, 0, 0)");
});

// As a committee member on a tablet or a small laptop, I see when each sponsorship expires, however long the names.
test("reports-admin-sponsors-long-names need no sideways scrolling beside the menu", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");
  await page.route("**/api/v1/**sponsors**", async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    json.data[0].organization.name = "Hochschule für Angewandte Wissenschaften und Künste Hildesheim/Holzminden/Göttingen, Rechenzentrum";
    json.data[0].representative.full_name = "Maximiliana-Alexandra-Friederike von Hohenstein-Sigmaringen";
    await route.fulfill({ response, json });
  });

  for (const width of [768, 1024, 1280]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/membership/sponsors/");
    const row = page.locator("tbody tr").first();
    await expect(row.locator('td[data-stack-label="Expires"]')).toBeVisible();
    await expectNoSidewaysScroll(page);
  }
});

// As a committee member, I can read every statistics tile on any screen: a row's tiles are alike and no word is broken.
test("reports-admin-stats-tiles are even and break no word", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");
  await page.goto("/membership/stats/");
  await expectStatisticsLoaded(page);

  for (const width of [390, 768, 1024, 1280]) {
    await page.setViewportSize({ width, height: 900 });
    const rows = await page.locator(".stats-tiles").evaluateAll((tileRows) => tileRows.map((tileRow) => {
      const boxes = Array.from(tileRow.querySelectorAll(".stats-tile"), (box) => box.getBoundingClientRect());
      // Tiles that stand beside each other, keyed by their top edge.
      const lines = new Map<number, Set<number>>();
      for (const box of boxes) {
        const top = Math.round(box.top);
        lines.set(top, (lines.get(top) ?? new Set()).add(Math.round(box.height)));
      }
      return Array.from(lines.values(), (heights) => heights.size);
    }));
    expect(rows.flat().every((differentHeights) => differentHeights === 1), `even tiles at ${width}px`).toBe(true);

    const broken = await page.locator(".stats-tile").evaluateAll((contents) => {
      const words: string[] = [];
      for (const content of contents) {
        const walker = document.createTreeWalker(content, NodeFilter.SHOW_TEXT);
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
          for (const match of node.textContent!.matchAll(/\S+/g)) {
            const range = document.createRange();
            range.setStart(node, match.index);
            range.setEnd(node, match.index + match[0].length);
            // A broken word has a box on each of its lines; a clipped one reaches past the tile.
            const rects = Array.from(range.getClientRects());
            if (rects.length > 1 || rects.some((rect) => rect.right > content.getBoundingClientRect().right + 1)) {
              words.push(match[0]);
            }
          }
        }
      }
      return words;
    });
    expect(broken, `broken words at ${width}px`).toEqual([]);
    await expectNoSidewaysScroll(page);
  }
});

// As an admin on the account-deletion request change form, I can approve/delete or reject a request through change-form object tools.
test("reports-admin-account-deletion-object-tools", async ({ page }) => {
  await loginViaForm(page, "regular08", "password");
  await page.goto("/settings/?tab=privacy");

  await expect(page).toHaveURL(/\/settings\/\?tab=privacy/);
  await expect(page.getByRole("heading", { name: "Profile visibility", exact: true })).toBeVisible();
  const deletionCard = page.locator(".card.border-danger").filter({ hasText: "Delete my account" }).first();
  await deletionCard.getByRole("button", { name: "Request deletion..." }).click();
  const dialog = page.getByRole("dialog", { name: "Delete my account" });
  await dialog.getByLabel("Why are you requesting account deletion?").selectOption("privacy");
  await dialog.getByLabel("I understand that some records may be retained").check();
  await dialog.locator('input[name="current_password"]').fill("password");
  await dialog.getByRole("button", { name: "Submit deletion request", exact: true }).click();

  await expect(page.getByText("Your current deletion request status is")).toBeVisible();
  await expect(page.getByText("Under review", { exact: true })).toBeVisible();

  await logoutViaForm(page);
  await loginViaForm(page, "admin", "admin-password");
  await page.goto("/admin/core/accountdeletionrequest/");

  const deletionRow = page.locator("#result_list tbody tr").filter({ hasText: "regular08" }).first();
  await expect(deletionRow).toBeVisible();
  await deletionRow.getByRole("link").first().click();

  await expect(page.getByRole("button", { name: "Approve and delete", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Reject request", exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Approve and delete", exact: true }).click();
  const approveModal = page.locator("#account-deletion-approve-modal");
  await expect(approveModal).toBeVisible();
  await expect(approveModal.getByText("Approve this request and delete the FreeIPA account?")).toBeVisible();
  await approveModal.getByRole("button", { name: "Cancel", exact: true }).click();

  await page.getByRole("button", { name: "Reject request", exact: true }).click();
  const rejectModal = page.locator("#account-deletion-reject-modal");
  await expect(rejectModal).toBeVisible();
  await expect(rejectModal.getByText("Reject this account deletion request?")).toBeVisible();
  await rejectModal.getByRole("button", { name: "Cancel", exact: true }).click();
});

// As staff/superuser, I can open the Django admin from the global sidebar, and get back to Astra or my profile from it.
// As an admin on the IPA user change form, I can use templated object-tool buttons to queue a password reset email or disable all OTP tokens for that user.
// As an admin running the membership CSV importer, I can upload a CSV, preview the mapping results, inspect match stats, and verify the preview exposes the confirm-import affordance.
// As an admin running the organization CSV importer, I can upload a CSV, preview organizations to import, and inspect the representative selectors before any import submission.
// As an admin running the organization-membership CSV importer, I can preview skipped organization-membership rows before any import submission.
test("reports-admin-django-admin-and-imports", async ({ page }) => {
  await loginViaForm(page, "admin", "admin-password");
  await page.getByRole("link", { name: /Admin/ }).click();

  await expect(page).toHaveURL(/\/admin\/?$/);
  await expect(page.getByRole("heading", { name: "Dashboard", exact: true })).toBeVisible();

  await page.getByRole("link", { name: "Back to Astra", exact: true }).click();
  await expect(page).toHaveURL(/\/user\/admin\/$/);
  await page.goto("/admin/core/membership/");
  await page.locator("#jazzy-navbar .user-menu > a").click();
  await page.getByRole("link", { name: "See Profile", exact: true }).click();
  await expect(page).toHaveURL(/\/user\/admin\/$/);

  await page.goto("/admin/core/ipauser/regular01/change/");
  await expect(page.getByRole("button", { name: "Reset user's password", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Reset user's password", exact: true }).click();
  await expect(page.locator("#admin-password-reset-modal")).toBeVisible();
  if (await page.getByRole("button", { name: "Disable user's OTP tokens", exact: true }).isVisible()) {
    await page.getByRole("button", { name: "Disable user's OTP tokens", exact: true }).click();
    await expect(page.locator("#admin-disable-otp-modal")).toBeVisible();
    await page.locator("#admin-disable-otp-modal").getByRole("button", { name: "Cancel", exact: true }).click();
  }
  await page.locator("#admin-password-reset-modal").getByRole("button", { name: "Cancel", exact: true }).click();

  await page.goto("/admin/core/membershipcsvimportlink/import/");
  await page.selectOption("#id_membership_type", "individual");
  await page.locator("#id_import_file").setInputFiles({
    name: "membership-import.csv",
    mimeType: "text/csv",
    buffer: Buffer.from(
      "Name,Email,Active Member,Membership Start Date,Membership Type\nWave Seven,regular11@example.test,Active Member,2024-01-02,individual\n",
      "utf-8",
    ),
  });
  await expect(page.locator("#csv-header-preview")).toBeVisible();
  await expect(page.locator("#csv-header-preview")).toContainText("Email");
  await uploadAndPreviewIfNeeded(page);
  await expect(page.getByText(/Confirm import/i)).toBeVisible();

  await page.goto("/admin/core/organizationcsvimportlink/import/");
  await page.locator("#id_import_file").setInputFiles({
    name: "organizations.csv",
    mimeType: "text/csv",
    buffer: Buffer.from(
      "name,country_code,business_contact_name,business_contact_email,pr_marketing_contact_name,pr_marketing_contact_email,technical_contact_name,technical_contact_email,website\nWave 7 Browser Org,US,Biz Person,biz@example.org,PR Person,pr@example.org,Tech Person,tech@example.org,https://example.org\n",
      "utf-8",
    ),
  });
  await expect(page.locator("#csv-header-preview")).toBeVisible();
  await uploadAndPreviewIfNeeded(page);
  await expect(page.getByText("Organizations to Import", { exact: true })).toBeVisible();
  const representative = page.getByRole("combobox", { name: "Representative for Wave 7 Browser Org", exact: true });
  await expect(representative).toBeVisible();
  await expect(representative.locator("option:checked")).toHaveText("Unclaimed");

  await page.goto("/admin/core/organizationmembershipcsvimportlink/import/");
  await page.selectOption("#id_membership_type", { index: 1 });
  await page.locator("#id_import_file").setInputFiles({
    name: "organization-memberships.csv",
    mimeType: "text/csv",
    buffer: Buffer.from(
      "organization_id,organization_name,membership_start_date,committee_notes\n999999,Missing Org,2024-01-02,Missing row\n",
      "utf-8",
    ),
  });
  await expect(page.locator("#csv-header-preview")).toBeVisible();
  await uploadAndPreviewIfNeeded(page);
  await expect(page.getByText("Matches", { exact: true })).toBeVisible();
  await expect(page.getByRole("columnheader", { name: "Result", exact: true })).toBeVisible();
});