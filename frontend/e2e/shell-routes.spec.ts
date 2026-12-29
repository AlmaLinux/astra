import { expect, test } from "./support/test";

import { loginViaForm } from "./support/auth";
import { ensureMembershipManagementOpen } from "./support/ui";

// As a directory-capable user, I can open the Users directory, search users, and paginate through results.
// As an authenticated user, I can use the global navbar search and get scope-appropriate behavior.
// As an authenticated user, I can use the sidebar and footer as navigational workflows rather than treating them as passive chrome.
// As a user following static/legal/support routes, I can reach legal content and support entry points that appear elsewhere in the shell.
test("shell-routes-users-search-and-static-links", async ({ page }) => {
  await loginViaForm(page, "admin", "admin-password");
  await page.getByRole("link", { name: /Users/ }).click();

  await expect(page).toHaveURL(/\/users\/?$/);
  await expect(page.locator("[data-users-root]")).toBeVisible();
  await expect(page.getByText("Loading users...")).toHaveCount(0);
  await expect(page.getByText("Unable to load users right now.")).toHaveCount(0);

  const pageTwoLink = page.getByRole("link", { name: "2", exact: true }).first();
  await expect(pageTwoLink).toBeVisible();
  await pageTwoLink.click();
  await expect(page).toHaveURL(/page=2/);
  await page.goBack();
  await expect(page).toHaveURL(/\/users\/?$/);

  await page.getByLabel("Search users", { exact: true }).fill("regular0");
  await page.locator("form").filter({ has: page.getByLabel("Search users", { exact: true }) }).getByRole("button", { name: "Search", exact: true }).click();
  await expect(page).toHaveURL(/\/users\/\?q=regular0/);
  await expect(page.getByText("regular01", { exact: false })).toBeVisible();

  await page.locator("#global-search-input").fill("regular01");
  await expect(page.locator("#global-search-menu")).toBeVisible();
  await expect(page.locator("#global-search-menu")).toContainText(/regular01/i);
  await page.locator("#global-search-menu").getByRole("option", { name: /regular01/i }).first().click();
  await expect(page).toHaveURL(/\/user\/regular01\/?$/);

  // Enter straight after typing opens the first result, once it is in.
  await page.locator("#global-search-input").fill("regular02");
  await page.locator("#global-search-input").press("Enter");
  await expect(page).toHaveURL(/\/user\/regular02\/?$/);

  // The last row opens the full users list.
  await page.locator("#global-search-input").fill("regular0");
  await page.locator("#global-search-menu").getByRole("option", { name: "All users matching 'regular0'" }).click();
  await expect(page).toHaveURL(/\/users\/\?q=regular0$/);
  await page.goBack();

  await expect(page.getByRole("link", { name: /My Profile/ })).toBeVisible();
  await expect(page.getByRole("link", { name: /Groups/ })).toBeVisible();
  await expect(page.getByRole("link", { name: /Organizations/ })).toBeVisible();
  await expect(page.getByRole("link", { name: /Elections/ })).toBeVisible();
  await expect(page.getByRole("link", { name: /Admin/ })).toBeVisible();

  const supportLink = page.locator('footer a[href^="mailto:"]');
  await expect(supportLink).toBeVisible();
  await expect(supportLink).toHaveText("Contact Support");
  await expect(supportLink).toHaveAttribute("href", /^mailto:/);

  await page.getByRole("link", { name: "Privacy Policy", exact: true }).click();
  await expect(page).toHaveURL(/\/privacy-policy\/?$/);
  await expect(page.getByRole("heading", { name: "Privacy Policy", exact: true })).toBeVisible();

  await page.goto("/coc/");
  await expect(page).toHaveURL(/\/(coc|agreements)\//);
});

// As a phone user, I get a top bar that stays on one line, as tall as the sidebar's logo box.
test("shell-routes-phone-header-is-one-line", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await loginViaForm(page, "regular01", "password");

  for (const width of [390, 360]) {
    await page.setViewportSize({ width, height: 844 });
    const header = page.locator(".app-header");
    // A committee member has the most to fit: the notification bell too.
    await expect(header.getByLabel("Notifications", { exact: true })).toBeVisible();
    await expect(header.getByPlaceholder("Search", { exact: true })).toBeVisible();

    const logout = header.getByRole("button", { name: "Logout", exact: true });
    // Only the icon shows; the name is still there for Playwright and screen readers.
    await expect(logout).toHaveText("", { useInnerText: true });
    const headerBox = (await header.boundingBox())!;
    const logoBox = (await page.locator(".sidebar-brand").boundingBox())!;
    expect(headerBox.height, `top bar height at ${width}px`).toBe(logoBox.height);
    const logoutBox = (await logout.boundingBox())!;
    expect(logoutBox.x + logoutBox.width).toBeLessThanOrEqual(width);
  }
});

// As a keyboard user, I can see that the header's search field has the focus, in both colour schemes.
test("shell-routes-header-search-shows-focus", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");

  for (const colorScheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme });
    const search = page.locator("#global-search-input");
    await search.focus();
    // The ring, not only the slightly lighter fill.
    await expect(search).toHaveCSS("box-shadow", /0px 0px 0px 4px/);
    await search.blur();
  }
});

// As a membership operator, I can use the notifications dropdown as a cross-page entry point.
// As an authenticated user, I can use the sidebar and footer as navigational workflows rather than treating them as passive chrome.
test("shell-routes-notifications-and-sidebar", async ({ page }) => {
  await loginViaForm(page, "regular01", "password");

  await expect(page.locator('form[action="/logout/"] button')).toBeVisible();

  await ensureMembershipManagementOpen(page);
  await expect(page.getByRole("link", { name: /Requests/ })).toBeVisible();
  await expect(page.getByRole("link", { name: /Invitations/ })).toBeVisible();
  await expect(page.getByRole("link", { name: /Audit Log/ })).toBeVisible();
  await expect(page.getByRole("link", { name: /Sponsors/ })).toBeVisible();
  await expect(page.getByRole("link", { name: /Statistics/ })).toBeVisible();

  await page.getByLabel("Notifications", { exact: true }).click();
  const notificationsMenu = page.locator(".dropdown-menu.show").filter({ hasText: "Notifications" }).first();
  await expect(notificationsMenu).toBeVisible();

  const availableNotification = notificationsMenu.getByRole("link").filter({ hasText: /Pending requests|On hold requests|Accepted invitations/ }).first();
  await expect(availableNotification).toBeVisible();
  await availableNotification.click();
  await expect(page).toHaveURL(/\/(membership\/requests|membership\/account-invitations)\//);

  await page.goBack();
  await expect(page.locator('footer a[href^="mailto:"]')).toBeVisible();
  await expect(page.locator('form[action="/logout/"] button')).toBeVisible();
});
// The sidebar's logo box and the top bar sit side by side, so their bottom lines must read as one.
test("shell-routes-header-line runs level across the sidebar and the top bar", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await loginViaForm(page, "regular01", "password");
  await expect(page.locator(".sidebar-brand")).toBeVisible();

  const bottom = (selector: string) => page.locator(selector).evaluate((element) => element.getBoundingClientRect().bottom);
  expect(await bottom(".sidebar-brand")).toBe(await bottom(".app-header"));
});
