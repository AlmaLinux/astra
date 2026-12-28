import { expect, test } from "../support/test";

import { readAuthResetState } from "./resetState";
import { loginViaForm } from "../support/auth";

const authResetState = readAuthResetState();

// As an authenticated user, I can navigate across settings tabs.
// As a user, I can edit profile fields including names, pronouns, country, locale and timezone.
// As a user, I can edit my websites, RSS URLs, chat nicknames and GitHub/GitLab usernames under Socials.
test("settings-profile tabs expose the seeded profile editors and avatar controls", async ({ page }) => {
  const actor = authResetState.actors.regular05;

  await loginViaForm(page, actor.username, actor.password);
  await page.goto(`${authResetState.routes.settings_profile}&highlight=country_code`);

  await expect(page.locator("[data-settings-root]")).toBeVisible();
  await expect(page.locator('[data-settings-tab-pane="profile"]')).toHaveClass(/active/);
  await expect(page.locator('select[name="country_code"]')).toHaveClass(/settings-field-highlight/);
  await expect(page.locator('input[name="fasPronoun"]')).toHaveAttribute("list", "pronoun-options");
  await expect(page.locator("#pronoun-options option")).not.toHaveCount(0);
  await expect(page.locator('select[name="fasLocale"] option')).not.toHaveCount(0);
  await expect(page.locator('select[name="fasTimezone"] option')).not.toHaveCount(0);

  await page.locator('[data-settings-tab="emails"]').click();
  await expect(page).toHaveURL(/tab=emails/);
  await page.locator('[data-settings-tab="socials"]').click();
  await expect(page).toHaveURL(/tab=socials/);
  await expect(page.locator('[data-settings-tab="socials"]')).toHaveAttribute("aria-current", "page");
  await expect(page.getByLabel("GitHub username")).toHaveValue("regular05-gh");
  await expect(page.getByLabel("GitLab username")).toHaveValue("regular05-gl");
  await expect(page.getByLabel("Website or blog")).toHaveValue("https://regular05.example.test");
  await expect(page.getByLabel("RSS feed")).toHaveValue("https://regular05.example.test/feed.xml");
  await expect(page.getByLabel("Chat nicknames")).toHaveValue("@regular05");
  await expect(page.getByRole("button", { name: "Save socials" })).toBeVisible();
  await page.locator('[data-settings-tab="security"]').click();
  await expect(page).toHaveURL(/tab=security/);
  await page.locator('[data-settings-tab="privacy"]').click();
  await expect(page).toHaveURL(/tab=privacy/);

  await page.goto(`${authResetState.routes.settings_profile}&highlight=country_code`);
  await page.getByRole("button", { name: /change avatar/i }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await expect(page.getByRole("link", { name: /^change it on /i })).toBeVisible();
  await page.getByRole("button", { name: /close/i }).click();
  await expect(page.getByRole("button", { name: "Save profile" })).toBeVisible();
});

// As a user on a phone, I change section from a menu and nothing scrolls sideways.
test("settings on a phone picks the section from a menu", async ({ page }) => {
  const actor = authResetState.actors.regular05;

  await page.setViewportSize({ width: 390, height: 844 });
  await loginViaForm(page, actor.username, actor.password);
  await page.goto(authResetState.routes.settings_profile);

  const menu = page.locator("[data-settings-menu]");
  const emailsLink = page.locator('[data-settings-tab="emails"]');
  await expect(menu).toHaveText("Profile");
  await expect(emailsLink).toBeHidden();
  await menu.click();
  await emailsLink.click();

  await expect(page).toHaveURL(/tab=emails/);
  await expect(menu).toHaveText("Emails");
  await expect(emailsLink).toBeHidden();
  await expect(page.getByLabel("Red Hat Bugzilla email")).toBeVisible();
  const sidewaysScroll = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(await sidewaysScroll()).toBe(0);

  await menu.click();
  await page.locator('[data-settings-tab="socials"]').click();
  await expect(page).toHaveURL(/tab=socials/);
  await expect(menu).toHaveText("Socials");
  await expect(page.getByLabel("GitHub username")).toBeVisible();
  expect(await sidewaysScroll()).toBe(0);
});

// As a user whose save is refused, I keep everything I typed and see which field to correct.
test("settings-socials keeps what was typed when a save is refused", async ({ page }) => {
  const actor = authResetState.actors.regular06;

  await loginViaForm(page, actor.username, actor.password);
  await page.goto(authResetState.routes.settings_socials);

  const socials = page.locator('[data-settings-tab-pane="socials"]');
  const websites = socials.getByLabel("Website or blog");
  const gitHub = socials.getByLabel("GitHub username");
  await socials.getByLabel("GitLab username").fill("robin");
  await gitHub.fill("-robin-");
  await socials.getByRole("button", { name: /^Add (another )?website$/ }).click();
  await websites.nth(1).fill("https://robin.example.test");
  await socials.getByRole("button", { name: "Save socials" }).click();

  await expect(socials.getByRole("alert")).toHaveText("Your changes are not saved yet. Check GitHub username below.");
  await expect(socials.getByLabel("GitLab username")).toHaveValue("robin");
  await expect(gitHub).toHaveValue("-robin-");
  await expect(websites.nth(1)).toHaveValue("https://robin.example.test");
  await expect(socials.locator(".is-invalid")).toHaveCount(1);
});

// As a user, saving my socials or my profile changes neither the other section nor what I typed there.
test("settings saves profile and socials apart", async ({ page }) => {
  const actor = authResetState.actors.regular11;

  await loginViaForm(page, actor.username, actor.password);
  await page.goto(authResetState.routes.settings_profile);

  const profile = page.locator('[data-settings-tab-pane="profile"]');
  const socials = page.locator('[data-settings-tab-pane="socials"]');
  const profileTab = page.locator('[data-settings-tab="profile"]');
  const socialsTab = page.locator('[data-settings-tab="socials"]');
  await profile.getByLabel("Pronouns").fill("she / her / hers");
  await socialsTab.click();
  await socials.getByLabel("GitHub username").fill("saved-regular11");
  await socials.getByRole("button", { name: "Save socials" }).click();

  await expect(socials.getByText("Socials saved.")).toBeVisible();
  await expect(socials.getByText("You have unsaved changes in Profile.")).toBeVisible();
  await expect(profileTab.locator("[data-settings-unsaved]")).toBeVisible();

  await socials.getByLabel("GitLab username").fill("typed-regular11");
  await profileTab.click();
  await expect(profile.getByLabel("Pronouns")).toHaveValue("she / her / hers");
  await profile.getByRole("button", { name: "Save profile" }).click();

  await expect(profile.getByText("Profile saved.")).toBeVisible();
  await expect(profile.getByText("You have unsaved changes in Socials.")).toBeVisible();
  await expect(socialsTab.locator("[data-settings-unsaved]")).toBeVisible();
  await socialsTab.click();
  await expect(socials.getByLabel("GitLab username")).toHaveValue("typed-regular11");
});

// As a user, saving one section leaves what I typed in another, and tells me it is still unsaved.
test("settings keeps unsaved edits of one section through a save in another", async ({ page }) => {
  const actor = authResetState.actors.regular06;

  await loginViaForm(page, actor.username, actor.password);
  await page.goto(authResetState.routes.settings_emails);

  const bugzilla = page.getByLabel("Red Hat Bugzilla email");
  const emailsTab = page.locator('[data-settings-tab="emails"]');
  await bugzilla.fill("typed.regular06@example.test");
  await page.locator('[data-settings-tab="privacy"]').click();
  const privacy = page.locator('[data-settings-tab-pane="privacy"]');
  await privacy.getByLabel("Hide profile details").click();
  await privacy.getByRole("button", { name: "Save privacy settings" }).click();

  await expect(privacy.getByText("Privacy settings saved.")).toBeVisible();
  await expect(privacy.getByText("You have unsaved changes in Emails.")).toBeVisible();
  await expect(emailsTab.locator("[data-settings-unsaved]")).toBeVisible();

  await emailsTab.click();
  await expect(bugzilla).toHaveValue("typed.regular06@example.test");
});

// As a user, I can manage email and bugzilla email fields.
// As a user following an email-validation link, I can review the pending address change and choose whether to confirm or cancel it.
test("settings-emails exposes both address fields and supports primary confirm plus bugzilla cancel", async ({ page }) => {
  const actor = authResetState.actors.regular08;

  await loginViaForm(page, actor.username, actor.password);
  await page.goto(authResetState.routes.settings_emails);

  await expect(page.getByLabel("Email address")).toHaveValue("regular08@example.test");
  await expect(page.getByLabel("Red Hat Bugzilla email")).toBeVisible();

  await page.goto(authResetState.routes.settings_email_validate_primary);
  await expect(page.locator("[data-settings-email-validation-root]")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Confirm email address change" })).toBeVisible();
  await expect(page.getByText("updated-regular08@example.test")).toBeVisible();
  await expect(page.getByRole("link", { name: /^cancel$/i })).toHaveAttribute("href", authResetState.routes.settings_emails);
  await page.getByRole("button", { name: /^confirm$/i }).click();

  await expect(page.locator("#main").getByText("Your email address has been validated.")).toBeVisible();
  await page.getByRole("link", { name: "Back to email settings" }).click();
  await expect(page).toHaveURL(/tab=emails/);
  await expect(page.locator('[data-settings-tab-pane="emails"]')).toHaveClass(/active/);
  await expect(page.getByLabel("Email address")).toHaveValue("updated-regular08@example.test");

  await page.goto(authResetState.routes.settings_email_validate_bugzilla);
  await expect(page.locator("[data-settings-email-validation-root]")).toBeVisible();
  await expect(page.getByText("Red Hat Bugzilla email")).toBeVisible();
  await page.getByRole("link", { name: /^cancel$/i }).click();
  await expect(page).toHaveURL(/tab=emails/);
});

// As a user who asked for a new address, I still see that it waits for its link after a reload.
test("settings-emails keeps showing an address that waits for its link", async ({ page }) => {
  const actor = authResetState.actors.regular09;

  await loginViaForm(page, actor.username, actor.password);
  await page.goto(authResetState.routes.settings_emails);
  await page.getByLabel(/^Email address/).fill("waiting-regular09@example.test");
  await page.getByRole("button", { name: "Save email addresses" }).click();

  const pending = page.locator('[data-pending-email="mail"]');
  await expect(pending).toContainText("Confirm waiting-regular09@example.test");
  await page.reload();
  await expect(pending).toContainText("Until you open it, we keep using regular09@example.test.");
  await expect(page.getByLabel(/^Email address/)).toHaveValue("regular09@example.test");
});

// As a user, I can manage keys.
test("settings-keys lists the GPG and SSH keys as editable rows", async ({ page }) => {
  const actor = authResetState.actors.regular09;

  await loginViaForm(page, actor.username, actor.password);
  await page.goto(authResetState.routes.settings_keys);

  await expect(page.getByLabel("GPG key IDs")).toHaveValue("ABCDEF0123456709");
  await expect(page.getByLabel("SSH public keys")).toHaveValue(/^ssh-ed25519 /);
  await expect(page.getByRole("button", { name: "Add SSH key" })).toBeVisible();
});

// As a user, I can change password and manage OTP tokens.
test("settings-security exposes password fields, no-token state, and the add-token modal flow", async ({ page }) => {
  const actor = authResetState.actors.regular10;

  await loginViaForm(page, actor.username, actor.password);
  await page.goto(authResetState.routes.settings_security);

  // Required fields' labels end with a visually hidden "Required", so match the start of the name.
  await expect(page.getByLabel(/^Current password/)).toBeVisible();
  await expect(page.getByLabel(/^New password/)).toBeVisible();
  await expect(page.getByLabel(/^Confirm new password/)).toBeVisible();
  await expect(page.getByRole("button", { name: /change password/i })).toBeVisible();
  await expect(page.getByText("You have no OTP tokens")).toBeVisible();
  await expect(page.getByText(/Not only numbers, not a common password\./)).toBeVisible();

  // A mistyped confirmation is refused by the server before FreeIPA is asked anything.
  await page.getByLabel(/^Current password/).fill(actor.password);
  await page.getByLabel(/^New password/).fill("first-Passw0rd-typed");
  await page.getByLabel(/^Confirm new password/).fill("second-Passw0rd-typed");
  await page.getByRole("button", { name: "Change password" }).click();
  // Scoped: the page's live region repeats errors.
  const security = page.locator('[data-settings-tab-pane="security"]');
  await expect(security.getByText("This does not match the new password.")).toBeVisible();
  await expect(page.getByLabel(/^Confirm new password/)).toHaveClass(/is-invalid/);

  await page.getByRole("button", { name: /add otp token/i }).click();
  const modal = page.locator("#add-token-modal");
  await expect(modal).toBeVisible();
  await expect(modal.getByLabel("Token name")).toBeVisible();
  await expect(modal.getByLabel("Enter your current password")).toBeVisible();
  await expect(modal.getByRole("button", { name: /generate otp token/i })).toBeVisible();
  await expect(modal).toContainText("This turns on two-factor authentication for good.");

  // No token is created: only a right code does that.
  await modal.getByLabel("Enter your current password").fill(actor.password);
  await modal.getByRole("button", { name: /generate otp token/i }).click();
  const setup = page.locator("#otp-modal");
  await expect(setup.getByRole("img", { name: "OTP QR code" })).toBeVisible();
  await setup.getByRole("textbox").fill("not-a-code");
  await setup.getByRole("button", { name: "Turn on two-factor" }).click();
  await expect(setup.getByText("That code is wrong or has expired. Enter the current one.")).toBeVisible();
  await setup.getByRole("button", { name: "Cancel" }).click();
  await expect(setup).toHaveCount(0);
});

// As a user with tokens, I can fill every token dialog by its labels: no two fields share an id.
test("settings-security token dialogs label their own fields", async ({ page }) => {
  const actor = authResetState.actors.regular10;
  // The fake FreeIPA has no tokens, so the real response gets two.
  await page.route("**/api/v1/settings/detail*", async (route) => {
    const response = await route.fetch();
    const payload = await response.json();
    payload.security.using_otp = true;
    payload.security.otp_tokens = [
      { description: "Phone", unique_id: "token-1", disabled: false },
      { description: "Key", unique_id: "token-2", disabled: false },
    ];
    await route.fulfill({ response, json: payload });
  });
  const doubledIds = () => page.evaluate(() => {
    const ids = Array.from(document.querySelectorAll("[id]"), (element) => element.id);
    return ids.filter((id, index) => ids.indexOf(id) !== index);
  });

  await loginViaForm(page, actor.username, actor.password);
  await page.goto(authResetState.routes.settings_security);

  await page.getByRole("button", { name: "Delete token Phone" }).click();
  const dialog = page.locator("#otp-token-action-modal");
  expect(await doubledIds()).toEqual([]);
  for (const name of [/^Enter your current password/, /^OTP code/]) {
    const input = dialog.getByLabel(name);
    await dialog.locator("label").filter({ hasText: name }).click();
    await expect(input).toBeFocused();
  }
  await dialog.getByRole("button", { name: "Cancel" }).click();

  await page.getByRole("button", { name: "Add OTP token" }).click();
  expect(await doubledIds()).toEqual([]);
  await expect(page.locator("#add-token-modal").getByLabel(/^OTP code/)).toBeVisible();
  await page.locator("#add-token-modal").getByRole("button", { name: "Close" }).click();

  await page.locator('[data-settings-tab="privacy"]').click();
  await page.getByRole("button", { name: "Request deletion..." }).click();
  expect(await doubledIds()).toEqual([]);
  const deletion = page.getByRole("dialog", { name: "Delete my account" });
  await deletion.locator("label").filter({ hasText: "Current password" }).click();
  await expect(deletion.getByLabel(/^Current password/)).toBeFocused();
});

// As a user on a phone, I can read the whole chat nickname I type.
test("settings-socials on a phone puts the chat nickname on its own line", async ({ page }) => {
  const actor = authResetState.actors.regular05;

  await page.setViewportSize({ width: 390, height: 844 });
  await loginViaForm(page, actor.username, actor.password);
  await page.goto(authResetState.routes.settings_socials);
  const nickname = page.getByLabel("Chat nicknames");
  await expect(nickname).toHaveValue("@regular05");
  const input = (await nickname.boundingBox())!;
  const protocol = (await page.getByLabel("Chat protocol").boundingBox())!;
  const table = (await page.locator("table", { has: nickname }).boundingBox())!;

  expect(input.y).toBeGreaterThanOrEqual(protocol.y + protocol.height);
  expect(input.width).toBeGreaterThan(table.width - 20);
  // One rule under the whole entry: none cuts through it between the protocol and the nickname.
  for (const cell of await page.getByRole("row").filter({ has: nickname }).getByRole("cell").all()) {
    await expect(cell).toHaveCSS("border-bottom-width", "0px");
  }
});

// As a user, I can save privacy settings and request account deletion.
test("settings-privacy exposes the visibility checkbox and deletion-request form", async ({ page }) => {
  const actor = authResetState.actors.regular11;

  await loginViaForm(page, actor.username, actor.password);
  await page.goto(authResetState.routes.settings_privacy);

  const privacyCheckbox = page.getByLabel("Hide profile details");
  await expect(privacyCheckbox).toBeVisible();
  await expect(page.getByRole("button", { name: /save privacy settings/i })).toBeVisible();

  const privacyPane = page.locator('[data-settings-tab-pane="privacy"]');
  const deletionCard = privacyPane.locator(".card.border-danger");
  await deletionCard.getByRole("button", { name: "Request deletion..." }).click();
  const dialog = page.getByRole("dialog", { name: "Delete my account" });
  await expect(dialog.getByLabel("Why are you requesting account deletion?")).toHaveValue("");
  await expect(dialog.locator('input[name="current_password"]')).toBeVisible();
  await expect(dialog.getByRole("button", { name: /submit deletion request/i })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
});

// As a user, I can review and sign agreements.
test("settings-agreements can open agreement detail and sign an unsigned agreement", async ({ page }) => {
  const actor = authResetState.actors.regular12;

  await loginViaForm(page, actor.username, actor.password);
  await page.goto(authResetState.routes.settings_agreements);

  const agreements = page.locator('[data-settings-tab-pane="agreements"]');
  const agreementRow = agreements.locator("li", { hasText: authResetState.agreements.optional_unsigned.cn });
  await expect(agreementRow).toBeVisible();
  // People see an agreement before they sign it: the list itself can't.
  await expect(agreements.getByRole("button", { name: /sign/i })).toHaveCount(0);
  await agreementRow.getByRole("link", { name: "Read and sign" }).click();
  await expect(page).toHaveURL(new RegExp(`agreement=${authResetState.agreements.optional_unsigned.cn}$`));
  await expect(page.getByRole("button", { name: /^sign$/i })).toBeVisible();
  await page.getByRole("button", { name: /^sign$/i }).click();

  await expect(page).toHaveURL(/tab=agreements/);
  await expect(agreementRow.getByText("Signed", { exact: true })).toBeVisible();
  await expect(agreementRow.getByRole("link", { name: "View" })).toBeVisible();
});

// As a user, I can leave an active membership from settings.
test("settings-membership exposes the self-service leave-membership form", async ({ page }) => {
  const actor = authResetState.actors.regular03;

  await loginViaForm(page, actor.username, actor.password);
  await page.goto(authResetState.routes.settings_membership);

  await expect(page.locator('[data-settings-tab-pane="membership"]')).toHaveClass(/active/);
  const membershipPane = page.locator('[data-settings-tab-pane="membership"]');
  await membershipPane.getByRole("button", { name: "Leave membership", exact: true }).click();

  const dialog = page.getByRole("dialog", { name: /^Leave .+ membership\?$/ });
  await expect(dialog.locator('select[name="reason_category"]')).toHaveValue("");
  await expect(dialog.locator('textarea[name="reason_text"]')).toBeVisible();
  await expect(dialog.locator('input[name="current_password"]')).toBeVisible();
  await expect(dialog.getByRole("button", { name: "Leave membership", exact: true })).toBeVisible();
  await dialog.getByRole("button", { name: "Keep membership" }).click();
  await expect(dialog).toHaveCount(0);
});