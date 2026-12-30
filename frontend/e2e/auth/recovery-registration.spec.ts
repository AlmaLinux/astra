import { loginViaForm } from "../support/auth";
import { expect, test } from "../support/test";

import { readAuthResetState } from "./resetState";

const authResetState = readAuthResetState();
const ACTIVATED_PASSWORD = "Activated-password-123!";

// As an anonymous visitor, I can request a password reset.
test("public-auth-password-reset-request shell renders", async ({ page }) => {
  await page.goto(authResetState.routes.password_reset_request);
  await expect(page.locator("[data-auth-recovery-password-reset-shell]")).toBeVisible();
  await expect(page.getByLabel("Username or email")).toBeVisible();
  await expect(page.getByRole("link", { name: /back to login/i })).toBeVisible();
  await expect(page.getByRole("button", { name: /send reset email/i })).toBeVisible();
});

// As an owner whose account wrong passwords have blocked, I can approve my browser from a mailed link and log in.
test("public-auth-browser-approval gets a blocked account's owner back in", async ({ page }) => {
  const { username, password } = authResetState.actors.browser_approval;
  const submitLogin = async (attempt: string): Promise<number> => {
    await page.getByLabel("Username", { exact: true }).fill(username);
    await page.getByLabel("Password", { exact: true }).fill(attempt);
    const answered = page.waitForResponse((response) => response.request().method() === "POST");
    await page.getByRole("button", { name: /log in/i }).click();
    const status = (await answered).status();
    await page.waitForLoadState();
    return status;
  };
  const approvalLink = page.getByRole("link", { name: "Email me a link to approve this browser" });

  await page.goto(authResetState.routes.login);
  for (let guess = 0; guess < 4; guess += 1) {
    expect(await submitLogin("wrong-password")).toBe(200);
  }
  await expect(approvalLink).toHaveCount(0);
  expect(await submitLogin(password)).toBe(429);

  await approvalLink.click();
  await page.getByLabel("Username or email").fill(username);
  await page.getByRole("button", { name: /send approval link/i }).click();
  await expect(page).toHaveURL(/\/login\/?$/);
  await expect(page.getByText("an email with a link to approve this browser has been sent").first()).toBeVisible();

  // The mailed link: the E2E stack delivers no mail, so the reset command signs the same one.
  await page.goto(authResetState.routes.browser_approval_confirm);
  await expect(page.locator("[data-auth-recovery-browser-approval-confirm-shell]")).toContainText(username);
  await page.getByRole("button", { name: /approve this browser/i }).click();
  await expect(page).toHaveURL(/\/login\/?$/);
  await expect(page.getByText("This browser is approved. Please log in.").first()).toBeVisible();

  await loginViaForm(page, username, password);
});

// As a user with an expired password or OTP sync need, I can reach the specialized recovery shells.
test("public-auth-specialized-recovery shells render", async ({ page }) => {
  await page.goto(authResetState.routes.password_expired);
  await expect(page.locator("[data-auth-recovery-password-expired-shell]")).toBeVisible();
  await expect(page.getByRole("heading", { name: /you must change your password/i })).toBeVisible();
  await expect(page.getByRole("link", { name: /back to login/i })).toBeVisible();

  await page.goto(authResetState.routes.otp_sync);
  await expect(page.locator("[data-auth-recovery-otp-sync-shell]")).toBeVisible();
  await expect(page.getByRole("heading", { name: /synchronize otp token/i })).toBeVisible();
  await expect(page.getByRole("button", { name: /synchronize token/i })).toBeVisible();
});

// As a new user, I can fill in my account details and reach the email-validation step.
test("public-auth-register creates a stage user and moves on to email validation", async ({ page }) => {
  const username = "signup-submit-01";

  await page.goto(authResetState.routes.register);
  await expect(page.locator("[data-register-shell]")).toBeVisible();
  await expect(page.getByText("Step 1 of 3: Account details")).toBeVisible();
  await expect(page.getByRole("link", { name: /^login$/i })).toBeVisible();

  await page.getByLabel("Username").fill(username);
  await page.getByLabel("First name").fill("Signup");
  await page.getByLabel("Last name").fill("Submit");
  await page.getByLabel("Email address").fill(`${username}@example.test`);
  await page.getByLabel("I am over 16 years old").check();
  await page.getByRole("button", { name: /^register$/i }).click();

  await expect(page).toHaveURL(new RegExp(`/register/confirm/\\?username=${username}$`));
  await expect(page.getByText("Step 2 of 3: Verify your email")).toBeVisible();
  await expect(page.getByText(username, { exact: true })).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);

  // This browser registered, so it sees the address and may correct it.
  await expect(page.getByText(`${username}@example.test`, { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Change address" }).click();
  await page.getByLabel(/^Email address/).fill(`${username}-fixed@example.test`);
  await page.getByRole("button", { name: "Send the link there" }).click();

  await expect(page.getByText(`${username}-fixed@example.test`, { exact: true })).toBeVisible();
  await expect(page.getByText("We sent a link to the address shown below.")).toBeVisible();
});

// As a visitor following a valid password-reset token, I can open `/password-reset/confirm/?token=...`, set a new password, and supply an OTP code when the account requires it.
test("public-auth-password-reset-confirm renders the password and OTP-aware form", async ({ page }) => {
  await page.goto(authResetState.routes.password_reset_confirm);
  await expect(page.locator("[data-auth-recovery-password-reset-confirm-shell]")).toBeVisible();
  // The card's heading; the page's main one says the same to screen readers only.
  await expect(page.getByRole("heading", { level: 2, name: /set a new password/i })).toBeVisible();
  await expect(page.locator('input[name="password"]')).toBeVisible();
  await expect(page.locator('input[name="password_confirm"]')).toBeVisible();
  await expect(page.locator('input[name="otp"]')).toBeVisible();
  await expect(page.getByRole("link", { name: /back to login/i })).toBeVisible();
  await expect(page.getByRole("button", { name: /update password/i })).toBeVisible();
});

// As a registrant on `/register/confirm/?username=...`, I can review the email-validation step and resend the verification email.
test("public-auth-register-confirm can resend the staged verification email", async ({ page }) => {
  await page.goto(authResetState.routes.register_confirm);

  await expect(page.locator("[data-register-confirm-shell]")).toBeVisible();
  await expect(page.getByText("Step 2 of 3: Verify your email")).toBeVisible();
  await expect(page.getByText("signup-confirm-01", { exact: true })).toBeVisible();
  // Anyone can open this page for any username, so the pending address must stay hidden.
  await expect(page.getByText("signup-confirm-01@example.test")).toHaveCount(0);

  await page.getByRole("button", { name: /resend email/i }).click();
  await expect(page).toHaveURL(/\/register\/confirm\/\?username=signup-confirm-01$/);
  await expect(
    page.getByText(
      "If a registration is pending for this username, its address validation email has been sent again. Make sure it did not land in your spam folder. Already activated? Please log in.",
    ),
  ).toBeVisible();
});

// As a registrant following a valid activation token, I can open `/register/activate/?token=...`, choose a password, and activate the account.
test("public-auth-register-activate can choose a password and activate the staged account", async ({ page }) => {
  await page.goto(authResetState.routes.register_activate);

  await expect(page.locator("[data-register-activate-shell]")).toBeVisible();
  await expect(page.getByText("Step 3 of 3: Choose a password")).toBeVisible();
  await page.locator('input[name="password"]').fill(ACTIVATED_PASSWORD);
  await page.locator('input[name="password_confirm"]').fill(ACTIVATED_PASSWORD);
  await page.getByRole("button", { name: /^activate$/i }).click();

  await expect(page).toHaveURL(/\/login\/?$/);
  // The exact success text: the warnings for a failed password step also start "Your account has been created".
  await expect(
    page.getByText("Congratulations, your account has been created! Go ahead and sign in to proceed.").first(),
  ).toBeVisible();

  await loginViaForm(page, "signup-activate-01", ACTIVATED_PASSWORD);
});
// Submitting focuses the first wrong control; the focus colour must not paint over its invalid one.
test("public-auth-register keeps a focused wrong checkbox marked as wrong", async ({ page }) => {
  await page.goto("/register/");
  await page.getByLabel("Username").fill("signup-focus-01");
  await page.getByLabel("First name").fill("Sign");
  await page.getByLabel("Last name").fill("Up");
  await page.getByLabel("Email address").fill("signup-focus-01@example.test");
  await page.getByRole("button", { name: "Register", exact: true }).click();

  const checkbox = page.getByLabel(/I am over 16 years old/);
  await expect(checkbox).toBeFocused();
  const labelColour = await page.locator(".form-check-label").evaluate((label) => getComputedStyle(label).color);
  await expect(checkbox).toHaveCSS("border-top-color", labelColour);
});
