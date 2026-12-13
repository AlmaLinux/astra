import { expect, type Page } from "@playwright/test";

export async function loginViaForm(page: Page, username: string, password: string): Promise<void> {
  await page.goto("/login/");
  await page.getByLabel("Username", { exact: true }).fill(username);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: /log in/i }).click();
  // Without this, a caller's next goto() can abort the login POST before the session cookie is set.
  await page.waitForURL((url) => !url.pathname.endsWith("/login/"));
}

export async function logoutViaForm(page: Page): Promise<void> {
  await page.locator('form[action="/logout/"] button').click();
  await expect(page).toHaveURL(/\/login\/?$/);
}
