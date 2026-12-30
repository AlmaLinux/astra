import { expect, type Locator, type Page } from "@playwright/test";

export async function ensureMembershipManagementOpen(page: Page): Promise<void> {
  // AdminLTE's script at the end of the page wires treeview clicks; an earlier click just follows href="#".
  await page.waitForLoadState("load");
  if (!(await page.getByRole("link", { name: /Audit Log/ }).isVisible())) {
    await page.getByRole("link", { name: /Membership Management/ }).click();
  }
}

// One press opens and the next closes. AdminLTE's script also clicks some controls on Enter and Space, so
// only a real browser shows whether a press toggles once.
export async function expectKeyboardToggle(toggle: Locator): Promise<void> {
  await toggle.focus();
  for (const key of ["Enter", "Space"]) {
    await toggle.press(key);
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
    await toggle.press(key);
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
  }
}

export function cardByHeading(page: Page, headingName: string | RegExp): Locator {
  return page.locator(".card").filter({ has: page.getByRole("heading", { name: headingName }) }).first();
}

// Neither the page nor any table's scrolling box is wider than what it is shown in.
export async function expectNoSidewaysScroll(page: Page): Promise<void> {
  const overflows = await page.evaluate(() => [document.documentElement, ...document.querySelectorAll(".table-responsive")]
    // A visually hidden box, 1 px wide, has nothing for anyone to scroll.
    .filter((box) => box.clientWidth > 1)
    .map((box) => box.scrollWidth - box.clientWidth));
  expect(Math.max(...overflows)).toBeLessThanOrEqual(0);
}

// Bulk-action tables key each row by its `selected` checkbox, whose value is the row's id.
export function selectionCheckbox(card: Locator, id: number): Locator {
  return card.locator(`tbody input[type="checkbox"][name="selected"][value="${id}"]`);
}

export function selectableRow(card: Locator, id: number): Locator {
  return card.locator(`tbody tr:has(input[type="checkbox"][name="selected"][value="${id}"])`);
}

// The committee's request queue: one section per status, one card per request.
export function requestsSection(page: Page, scope: "pending" | "on_hold"): Locator {
  return page.locator(`section[data-requests-section="${scope}"]`);
}

export function requestCard(section: Locator, id: number): Locator {
  return section.locator(`[data-membership-request="${id}"]`);
}

export function profileRequestLink(page: Page, name: RegExp): Locator {
  return page.locator('a[href*="/membership/request/"]').filter({ hasText: name }).first();
}

// Waits out the background email run behind the mail progress dialog, then dismisses it.
export async function expectMailProgressToComplete(scope: Page | Locator, countsText: RegExp): Promise<void> {
  const counts = scope.locator("[data-mail-progress-counts]");
  await expect(counts).toContainText(countsText);
  const continueButton = scope.locator("[data-mail-progress-continue]");
  await expect(continueButton).toBeEnabled({ timeout: 300_000 });
  await continueButton.click();
  await expect(counts).toHaveCount(0);
}

// Picks `value` in an AJAX-backed select2 field, waiting for its search request so the result list is current.
export async function selectFromSelect2(page: Page, fieldName: string, value: string): Promise<void> {
  const select = page.locator(`select[name="${fieldName}"]`);
  await expect(select).toHaveCount(1);
  const ajaxUrl = await select.getAttribute("data-ajax-url");
  if (!ajaxUrl) {
    throw new Error(`Select2 field ${fieldName} is missing data-ajax-url`);
  }
  const ajaxPath = new URL(ajaxUrl, "http://127.0.0.1").pathname;

  const select2Container = select.locator("xpath=following-sibling::span[contains(@class, 'select2')]");
  await expect(select2Container).toBeVisible();
  // Pages disable their controls until an action's refresh finishes; a disabled select2 won't open.
  await expect(select).toBeEnabled();
  await select2Container.click();

  const searchResponse = page.waitForResponse((response) => {
    const responseUrl = new URL(response.url());
    return responseUrl.pathname === ajaxPath
      && responseUrl.searchParams.get("q") === value
      && response.request().method() === "GET";
  });
  const searchInput = page.locator(".select2-container--open .select2-search__field");
  await searchInput.fill("");
  await searchInput.pressSequentially(value);
  const response = await searchResponse;
  if (!response.ok()) {
    throw new Error(`Select2 search for ${fieldName} returned ${response.status()}: ${await response.text()}`);
  }

  const result = page.locator(".select2-results__option").filter({ hasText: value }).first();
  await expect(result).toBeVisible();
  await result.click();
  await expect(select).toHaveValue(value);
}
