import type { Locator } from "@playwright/test";

import { readOrganizationsResetState } from "./organizations/resetState";
import { expectAccessible } from "./support/axe";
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
  await expect(supportLink).toHaveText("Contact support");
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

// As anyone using assistive technology or the keyboard, the main pages give me nothing axe objects to.
const signedOutPaths = [
  "/login/",
  "/register/",
  "/register/confirm/",
  "/register/activate/",
  "/password-reset/",
  "/password-reset/confirm/",
  "/password-expired/",
  "/otp/sync/",
  "/privacy-policy/",
  "/agreements/AlmaLinux%20Community%20Code%20of%20Conduct/",
];
for (const path of signedOutPaths) {
  test(`shell-routes-accessibility signed out ${path}`, async ({ page }) => {
    for (const width of [1280, 390]) {
      await page.setViewportSize({ width, height: 844 });
      await page.goto(path);
      await expect(page.locator(".app-main .card :is(input, p, .alert):visible").first()).toBeVisible();
      await expectAccessible(page);
      await expect(page.getByRole("heading", { level: 1 }), `main headings at ${width}px`).toHaveCount(1);
    }
  });
}

// As a screen reader user, the side menu's links keep their names when the menu is folded or closed.
test("shell-routes-accessibility folded and closed side menu", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await loginViaForm(page, "regular01", "password");
  await page.getByRole("button", { name: "Toggle sidebar" }).click();
  await expect(page.locator("body")).toHaveClass(/sidebar-collapse/);
  await expectAccessible(page);

  await page.setViewportSize({ width: 390, height: 844 });
  await page.reload();
  await expect(page.locator("body")).toHaveClass(/sidebar-collapse/);
  await expectAccessible(page);
});

// As a screen reader user, the header's search list is a list of options under named groups.
test("shell-routes-accessibility open search list", async ({ page }) => {
  await loginViaForm(page, "admin", "admin-password");
  await page.locator("#global-search-input").fill("regular0");
  await expect(page.locator("#global-search-menu").getByRole("option").first()).toBeVisible();
  await expectAccessible(page);
});

// As a committee member, I can name the representative picker of an organization.
test("shell-routes-accessibility organization representative picker", async ({ page }) => {
  await loginViaForm(page, "admin", "admin-password");
  await page.goto(`${myOrganization()}edit/`);
  await page.getByRole("tab", { name: "Representative" }).click();
  // Emptied, the picker's text box has no pick to be named after.
  await page.locator(".select2-selection__clear:visible").click();
  await expect(page.getByRole("searchbox", { name: "Representative" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expectAccessible(page);
});

const myOrganization = (): string => readOrganizationsResetState().organizations.my_org.detail_url;

// Each page with something that only shows once it has its data; `follow` opens the first such link on it.
const signedInPages: { name: string; path: () => string; follow?: string; ready: string; as?: [string, string] }[] = [
  { name: "own profile", path: () => "/user/admin/", ready: "[data-user-profile-summary-vue-root]" },
  { name: "another profile", path: () => "/user/regular01/", ready: "[data-user-profile-summary-vue-root]" },
  { name: "settings", path: () => "/settings/?tab=profile", ready: ".app-content .card input" },
  { name: "users", path: () => "/users/", ready: "[data-users-root] a[href^='/user/']" },
  { name: "groups", path: () => "/groups/", ready: ".app-content a[href^='/group/']" },
  { name: "group", path: () => "/groups/", follow: ".app-content a[href^='/group/']", ready: "[data-group-detail-vue-root] .card" },
  { name: "organizations", path: () => "/organizations/", ready: ".app-content a[href^='/organization/']" },
  { name: "organization", path: myOrganization, ready: "[data-organization-detail-vue-root] .organization-hero" },
  { name: "organization editor", path: () => `${myOrganization()}edit/`, ready: ".app-content form input:visible" },
  // The request form is only for someone who signed the Code of Conduct, which the admin has not.
  { name: "membership request form", path: () => "/membership/request/", ready: ".app-content form input[type='radio']", as: ["regular01", "password"] },
  { name: "request queue", path: () => "/membership/requests/", ready: "[data-membership-request]" },
  {
    name: "membership request",
    path: () => "/membership/requests/",
    follow: "a[href^='/membership/request/']",
    ready: "[data-membership-request-detail-root] .card",
  },
  { name: "membership log", path: () => "/membership/log/", ready: ".app-content tbody tr" },
  { name: "membership statistics", path: () => "/membership/stats/", ready: ".app-content .stats-step" },
  { name: "sponsors", path: () => "/membership/sponsors/", ready: ".app-content tbody tr" },
  { name: "account invitations", path: () => "/membership/account-invitations/", ready: ".app-content table" },
  { name: "send mail", path: () => "/email-tools/send-mail/", ready: ".app-content .cm-editor" },
  { name: "email templates", path: () => "/email-tools/templates/", ready: ".app-content tbody tr" },
  { name: "email images", path: () => "/email-tools/images/", ready: ".app-content .card" },
];
for (const { name, path, follow, ready, as } of signedInPages) {
  test(`shell-routes-accessibility ${name}`, async ({ page }) => {
    const [username, password] = as ?? ["admin", "admin-password"];
    await loginViaForm(page, username, password);
    await page.goto(path());
    if (follow) {
      await page.locator(follow).first().click();
    }
    await expect(page.locator(ready).first()).toBeVisible();
    await expectAccessible(page);
  });
}

// As someone who folded the side menu to make room, it stays folded from page to page.
test("shell-routes-sidebar stays folded after a reload, without a jump", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await loginViaForm(page, "regular01", "password");
  const toggle = page.getByRole("button", { name: "Toggle sidebar" });
  const body = page.locator("body");
  // AdminLTE wires the toggle once the page has loaded.
  await page.waitForLoadState("load");
  await toggle.click();
  await expect(body).toHaveClass(/sidebar-collapse/);

  // Every width the menu is drawn with, from the first frame on.
  await page.addInitScript(() => {
    const widths: number[] = [];
    (window as unknown as { sidebarWidths: number[] }).sidebarWidths = widths;
    const sample = () => {
      const sidebar = document.querySelector(".app-sidebar");
      if (sidebar) widths.push(sidebar.getBoundingClientRect().width);
      requestAnimationFrame(sample);
    };
    requestAnimationFrame(sample);
  });
  await page.reload();
  await expect(body).toHaveClass(/sidebar-collapse/);
  await page.waitForFunction(() => (window as unknown as { sidebarWidths: number[] }).sidebarWidths.length > 60);
  const widths = await page.evaluate(() => (window as unknown as { sidebarWidths: number[] }).sidebarWidths);
  expect(Math.max(...widths)).toBeLessThan(100);

  // On a phone the menu starts closed, and opening it there says nothing about the wide screen.
  await page.setViewportSize({ width: 390, height: 844 });
  await page.reload();
  await page.waitForLoadState("load");
  await expect(body).not.toHaveClass(/sidebar-open/);
  await toggle.click();
  await expect(body).toHaveClass(/sidebar-open/);
  await page.reload();
  await page.waitForLoadState("load");
  await expect(body).not.toHaveClass(/sidebar-open/);
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.reload();
  await expect(body).toHaveClass(/sidebar-collapse/);

  // Unfolding is remembered too.
  await page.waitForLoadState("load");
  await toggle.click();
  await expect(body).not.toHaveClass(/sidebar-collapse/);
  await page.reload();
  await page.waitForLoadState("load");
  await expect(body).not.toHaveClass(/sidebar-collapse/);
});

test("shell-routes-sidebar still folds when the browser blocks storage", async ({ page }) => {
  const errors: string[] = [];
  // AdminLTE's own script trips over blocked storage; only Astra's must not.
  page.on("pageerror", (error) => errors.push(error.stack ?? error.message));
  await page.addInitScript(() => {
    Object.defineProperty(window, "localStorage", {
      get() {
        throw new DOMException("blocked", "SecurityError");
      },
    });
  });
  await loginViaForm(page, "regular01", "password");
  await page.waitForLoadState("load");

  await page.getByRole("button", { name: "Toggle sidebar" }).click();
  await expect(page.locator("body")).toHaveClass(/sidebar-collapse/);
  expect(errors.filter((error) => error.includes("sidebar_state"))).toEqual([]);
});

// As a phone user, a page's buttons sit under its title, and a long unbroken name stays on the screen.
test("shell-routes-phone headers stack and break long words", async ({ page }) => {
  const { actors, organizations } = readOrganizationsResetState();
  await page.setViewportSize({ width: 390, height: 844 });
  await loginViaForm(page, actors.representative_observer.username, actors.representative_observer.password);
  const longWord = "W".repeat(60);
  const scrollWidth = () => page.evaluate(() => document.documentElement.scrollWidth);
  const boxOf = async (locator: Locator) => (await locator.boundingBox())!;

  await page.goto(organizations.my_org.detail_url);
  const header = page.locator(".app-content-header");
  const title = header.locator("h1");
  const edit = header.getByRole("link", { name: "Edit details" });
  const remove = header.getByRole("button", { name: "Delete organization" });
  await expect(remove).toBeVisible();
  await expect(page.locator("[data-organization-detail-vue-root] .organization-hero")).toBeVisible();
  const titleBox = await boxOf(title);
  expect((await boxOf(edit)).y).toBeGreaterThanOrEqual(titleBox.y + titleBox.height);
  expect((await boxOf(remove)).y).toBe((await boxOf(edit)).y);
  await title.evaluate((heading, word) => (heading.textContent = word), longWord);
  await page.locator(".organization-hero .h4").evaluate((name, word) => (name.textContent = word), longWord);
  expect(await scrollWidth()).toBeLessThanOrEqual(390);

  await page.goto(`/user/${actors.representative_observer.username}/`);
  const membership = page.locator("[data-membership-card-root] > li").first();
  const heading = membership.getByRole("heading", { name: "Membership" });
  await expect(heading).toBeVisible();
  const headingBox = await boxOf(heading);
  expect((await boxOf(membership.locator("a").first())).y).toBeGreaterThanOrEqual(headingBox.y + headingBox.height);
  await page.locator(".profile-username").evaluate((name, word) => (name.textContent = word), longWord);
  expect(await scrollWidth()).toBeLessThanOrEqual(390);
});
