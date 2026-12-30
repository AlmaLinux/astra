/// <reference types="node" />

import { type Locator, type Page } from "@playwright/test";
import { expect, test } from "./support/test";

import { loginViaForm } from "./support/auth";
import { expectKeyboardToggle, expectMailProgressToComplete, expectNoSidewaysScroll } from "./support/ui";

const tinyPng = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGBgAAAABQABpfZFQAAAAABJRU5ErkJggg==",
  "base64",
);

const existingTemplateName = "password-reset-success";
const existingTemplateSubject = "Your password has been reset";

async function fillCodeMirrorEditor(page: Page, index: number, value: string): Promise<void> {
  const editor = page.locator(".cm-content").nth(index);
  await editor.click();
  await page.keyboard.press("Control+A");
  await page.keyboard.insertText(value);
}

function rowForTemplate(page: Page, templateName: string): Locator {
  return page.locator("tbody tr").filter({ hasText: templateName }).first();
}

async function openSendMailWorkflow(page: Page): Promise<void> {
  await loginViaForm(page, "admin", "admin-password");
  await page.goto("/email-tools/send-mail/");

  await expect(page).toHaveURL(/\/email-tools\/send-mail\/?$/);
  // The form renders once its payload has loaded; load failures show as danger alerts instead of or above it.
  const root = page.locator("[data-send-mail-root]");
  await expect(root.locator("#send-mail-recipients-users")).toBeAttached();
  await expect(root.locator(".alert-danger")).toHaveCount(0);
}

async function selectExistingTemplate(page: Page): Promise<void> {
  const previewResponse = page.waitForResponse((response) => {
    return response.url().includes("/api/v1/email-tools/send-mail/render-preview")
      && response.request().method() === "POST";
  });
  await page.locator('select[name="email_template_id"]').selectOption({ label: existingTemplateName });
  await previewResponse;
  await expect(page.locator("#id_subject")).toHaveValue(existingTemplateSubject);
  await expect(page.locator("iframe[title='Rendered HTML preview']")).toBeVisible();
  await expect(page.locator("iframe[title='Rendered text preview']")).toBeVisible();
}

async function confirmSendAndExpectQueued(page: Page, recipientCount: number): Promise<void> {
  const plural = recipientCount === 1 ? "" : "s";

  await expect(page.locator("#send-mail-send-btn")).toBeEnabled();
  await page.locator("#send-mail-send-btn").click();
  const sendModal = page.locator("#send-mail-send-confirm-modal");
  await expect(sendModal).toBeVisible();
  await expect(
    sendModal.getByText(
      `Queue ${recipientCount} email${plural} for delivery using the current recipients and message contents?`,
    ),
  ).toBeVisible();
  await expect(sendModal.locator("#send-mail-send-confirm-btn")).toBeVisible();
  await sendModal.locator("#send-mail-send-confirm-btn").click();
  await expect(page.locator("#main").getByText(`${recipientCount} email${plural} queued.`, { exact: true })).toBeVisible();
  // Delivery runs in the background; the page reports it until acknowledged.
  await expectMailProgressToComplete(page, new RegExp(`\\d+ of ${recipientCount} emails? queued`));
}

function waitForRecipientsLoad(page: Page): Promise<unknown> {
  return page.waitForResponse((response) => {
    return response.url().includes("/api/v1/email-tools/send-mail/recipients")
      && response.request().method() === "POST";
  });
}

async function selectUserRecipients(page: Page, usernames: string[]): Promise<void> {
  const recipientsLoad = waitForRecipientsLoad(page);
  await page.locator("#id_user_usernames").evaluate((element, values) => {
    const select = element as HTMLSelectElement;
    for (const option of select.options) {
      option.selected = values.includes(option.value);
    }
    select.dispatchEvent(new Event("change", { bubbles: true }));
  }, usernames);
  await recipientsLoad;
}

// As a send-mail operator, I can choose recipients by group, users, CSV, or manual addresses.
// As a send-mail operator, I can inspect recipient count and optional headers before sending.
// As a send-mail operator, I can compose a templated message, preview it for the first recipient, and open the save-as template dialog without persisting changes.
// As a send-mail operator, I can explicitly confirm the final send action.
test("mail-tools-send-mail-workflow", async ({ page }) => {
  await openSendMailWorkflow(page);

  await page.getByRole("tab", { name: "Users", exact: true }).click();
  await expect(page.locator("#send-mail-recipients-users")).toHaveClass(/active/);

  await page.getByRole("tab", { name: "Manual", exact: true }).click();
  await expect(page.getByLabel("Addresses", { exact: true })).toBeVisible();

  await page.getByRole("tab", { name: "CSV file", exact: true }).click();
  await page.locator("#id_csv_file").setInputFiles({
    name: "mail-tools-recipients.csv",
    mimeType: "text/csv",
    buffer: Buffer.from("Email\nregular01@example.test\nregular02@example.test\n", "utf-8"),
  });

  await page.getByRole("button", { name: "Load file", exact: true }).click();

  await expect(page.locator("[data-send-mail-root]")).toBeVisible();
  await expect(page.locator("#send-mail-recipient-count")).toHaveText("2");

  await page.locator("#send-mail-extra-options-toggle").click();
  await expect(page.getByLabel("Cc:", { exact: true })).toBeVisible();
  await page.getByLabel("Cc:", { exact: true }).fill("cc@example.test");
  await page.getByLabel("Bcc:", { exact: true }).fill("bcc@example.test");
  await page.getByLabel("Reply to:", { exact: true }).fill("reply@example.test");

  await page.locator("#id_subject").fill("Wave 7 browser subject");
  await expect(page.locator("iframe[title='Rendered HTML preview']")).toBeVisible();
  await expect(page.locator("iframe[title='Rendered text preview']")).toBeVisible();

  await page.locator('[data-compose-action="save-as"]').click();
  const saveAsModal = page.getByRole("dialog").filter({ hasText: "Save email template as…" }).first();
  await expect(saveAsModal).toBeVisible();
  await expect(saveAsModal.getByText("Create a new template from the current subject and contents?")).toBeVisible();
  await expect(saveAsModal.getByLabel("New template name")).toBeFocused();
  await saveAsModal.getByLabel("New template name").fill(`wave7-save-as-${Date.now()}`);
  await saveAsModal.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(saveAsModal).not.toBeVisible();

  await confirmSendAndExpectQueued(page, 2);
});

// The previews change while one types; Back must still ask about the edits, not step through them.
for (const [name, path] of [["send-mail", "/email-tools/send-mail/"], ["election-editor", "/elections/0/edit/"]]) {
  test(`mail-tools-${name}-back-asks-after-editing`, async ({ page }) => {
    await loginViaForm(page, "admin", "admin-password");
    await page.goto(path);
    if (name === "send-mail") {
      // Send mail renders previews for the first recipient, so it needs one.
      await page.getByRole("tab", { name: "Users", exact: true }).click();
      await expect(page.locator("#id_user_usernames option")).not.toHaveCount(0);
      await selectUserRecipients(page, ["regular01"]);
    }
    const preview = page.frameLocator("iframe[title='Rendered HTML preview']").locator("body");
    for (const text of ["First draft", "Second draft"]) {
      await fillCodeMirrorEditor(page, 0, `<p>${text}</p>`);
      await expect(preview).toContainText(text);
    }

    const dialog = page.waitForEvent("dialog", { timeout: 5000 });
    await page.evaluate(() => window.history.back());
    const question = await dialog;
    expect(question.type()).toBe("beforeunload");
    await question.dismiss();
    await expect(preview).toContainText("Second draft");
  });
}

// As a send-mail operator, I can read the start of every line in the HTML editor (the lint gutter doesn't cover it).
test("mail-tools-send-mail-html-editor-gutter", async ({ page }) => {
  await openSendMailWorkflow(page);

  const htmlEditor = page.locator(".cm-editor").first();
  const gutters = await htmlEditor.locator(".cm-gutters").boundingBox();
  const content = await htmlEditor.locator(".cm-content").boundingBox();
  expect(gutters!.width).toBeGreaterThan(0);
  expect(content!.x).toBeGreaterThanOrEqual(gutters!.x + gutters!.width);
});

// As a send-mail operator, I can queue a templated message to explicitly selected users.
test("mail-tools-send-mail-users-workflow", async ({ page }) => {
  await openSendMailWorkflow(page);

  await page.getByRole("tab", { name: "Users", exact: true }).click();
  await expect(page.locator("#id_user_usernames option")).not.toHaveCount(0);
  await selectUserRecipients(page, ["regular01", "regular02"]);

  await expect(page.locator("#send-mail-recipients-users")).toHaveClass(/active/);
  await expect(page.locator("#send-mail-recipient-count")).toHaveText("2");

  await selectExistingTemplate(page);
  await confirmSendAndExpectQueued(page, 2);
});

// As a send-mail operator using the keyboard, I can open and close the additional options.
test("mail-tools-send-mail-additional-options-keyboard", async ({ page }) => {
  await openSendMailWorkflow(page);

  const toggle = page.getByRole("button", { name: "Additional options" });
  await expect(toggle).toHaveJSProperty("type", "button");
  await expectKeyboardToggle(toggle);
});

// As a send-mail operator, I can attach files for every recipient, one pick at a time, and remove one before sending.
test("mail-tools-send-mail-attachments", async ({ page }) => {
  await openSendMailWorkflow(page);

  await page.getByRole("tab", { name: "Manual", exact: true }).click();
  const recipientsLoad = waitForRecipientsLoad(page);
  await page.getByLabel("Addresses", { exact: true }).fill("attachments01@example.test");
  await recipientsLoad;
  await expect(page.locator("#send-mail-recipient-count")).toHaveText("1");
  await selectExistingTemplate(page);

  await page.locator("#send-mail-extra-options-toggle").click();
  const options = page.locator("#send-mail-extra-options");
  await expect(options).toBeVisible();
  const picker = options.locator("#send-mail-attachments");

  for (const [name, body] of [["agenda.txt", "Agenda"], ["notes.txt", "Notes"]]) {
    const upload = page.waitForResponse((response) => {
      return response.url().includes("/api/v1/email-tools/send-mail/attachments") && response.request().method() === "POST";
    });
    await picker.setInputFiles({ name, mimeType: "text/plain", buffer: Buffer.from(body) });
    expect((await upload).status()).toBe(200);
    await expect(options.getByText(name, { exact: true })).toBeVisible();
  }
  // Each pick uploads straight away, so the picker is free for the next file.
  await expect(options.locator('input[type="hidden"][name="attachment"]')).toHaveCount(2);

  await options.getByRole("button", { name: "Remove notes.txt", exact: true }).click();
  await expect(options.getByText("notes.txt", { exact: true })).toHaveCount(0);
  await expect(options.locator('input[type="hidden"][name="attachment"]')).toHaveCount(1);

  await confirmSendAndExpectQueued(page, 1);
});

// As a template manager, I can list templates, create new ones, edit details/content, preview rendered HTML/text, and delete unlocked templates.
// As a mail operator, I can manage uploaded images used by email templates.
test("mail-tools-template-manager-and-images", async ({ page }) => {
  // One long journey (edit, save-as, preview, delete, image upload and delete): about 20 s unloaded,
  // over the 30 s default when the host is busy.
  test.slow();
  await loginViaForm(page, "admin", "admin-password");
  await page.goto("/email-tools/templates/");

  await expect(page).toHaveURL(/\/email-tools\/templates\/?$/);
  await expect(page.locator("[data-email-templates-root]")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Email templates", exact: true })).toBeVisible();

  const templateName = `wave7-template-${Date.now()}`;
  await page.getByRole("link", { name: "New template", exact: true }).click();

  await expect(page.locator("[data-email-template-editor-root]")).toBeVisible();
  await page.getByLabel("Name:").fill(templateName);
  await page.getByLabel("Description:", { exact: true }).fill("Wave 7 browser-created template");
  // Subject is required, so its label also reads "Required".
  await page.getByLabel("Subject:").fill("Wave 7 template subject");
  await expect(page.locator(".cm-editor")).toHaveCount(2);
  await fillCodeMirrorEditor(page, 0, "<p>Template HTML body</p>");
  await fillCodeMirrorEditor(page, 1, "Template text body");
  await expect(page.locator("iframe[title='Rendered HTML preview']")).toHaveAttribute("srcdoc", /Template HTML body/);

  await page.getByRole("button", { name: "Save", exact: true }).click();

  // Creating opens the new template's edit page.
  await expect(page).toHaveURL(/\/email-tools\/templates\/\d+\/?$/);
  await expect(page.locator("[data-email-template-editor-root]")).toBeVisible();
  await expect(page.locator("#main").getByText(`Template ${templateName} created.`, { exact: true })).toBeVisible();
  await expect(page.getByLabel("Description:", { exact: true })).toHaveValue("Wave 7 browser-created template");
  await page.getByLabel("Description:", { exact: true }).fill("Wave 7 browser-edited template");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.locator("#main").getByText(`Saved template: ${templateName}.`, { exact: true })).toBeVisible();
  await page.getByRole("link", { name: "Back", exact: true }).click();

  await expect(page.locator("[data-email-templates-root]")).toBeVisible();
  const templateRow = rowForTemplate(page, templateName);
  await expect(templateRow).toBeVisible();
  await templateRow.getByRole("button", { name: "Delete", exact: true }).click();

  const deleteTemplateModal = page.locator("#email-template-delete-modal");
  await expect(deleteTemplateModal).toBeVisible();
  await expect(deleteTemplateModal.getByText(templateName)).toBeVisible();
  await deleteTemplateModal.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(page.locator("#main").getByText(`Deleted template: ${templateName}.`, { exact: true })).toBeVisible();
  await expect(rowForTemplate(page, templateName)).toHaveCount(0);

  await page.goto("/email-tools/images/");
  await expect(page).toHaveURL(/\/email-tools\/images\/?$/);
  await expect(page.locator("[data-mail-images-root]")).toBeVisible();
  await expect(page.getByRole("heading", { name: "How to use images in email templates", exact: true })).toBeVisible();
  await expect(page.getByText(/Inline \(embedded\) image/i)).toBeVisible();
  await expect(page.getByText(/External URL/i)).toBeVisible();

  const imageName = `wave7-image-${Date.now()}.png`;
  await page.getByLabel("Folder (optional)", { exact: true }).fill("wave7");
  await page.locator("#mail-images-upload-files").setInputFiles({
    name: imageName,
    mimeType: "image/png",
    buffer: tinyPng,
  });
  await page.locator('label[for="mail-images-overwrite"]').click();
  await expect(page.locator("#mail-images-overwrite")).toBeChecked();

  await page.getByRole("button", { name: "Upload", exact: true }).click();
  await expect(page.locator("#main").getByText("Uploaded image.", { exact: true })).toBeVisible();

  const imageRow = page.locator("tbody tr").filter({ hasText: imageName }).first();
  await expect(imageRow).toBeVisible();

  // On a phone each image is a block, so its address and buttons are in view.
  const wide = page.viewportSize()!;
  await page.setViewportSize({ width: 390, height: 844 });
  await expectNoSidewaysScroll(page);
  await page.setViewportSize(wide);

  await imageRow.getByRole("button", { name: "Delete", exact: true }).click();

  const deleteImageModal = page.locator("#delete-mail-image-modal");
  await expect(deleteImageModal).toBeVisible();
  await expect(deleteImageModal.getByText(imageName)).toBeVisible();
  await deleteImageModal.getByRole("button", { name: "Delete", exact: true }).click();
  // The list is below the instructions and the upload form, so the line at the top has to come to the reader.
  const deleted = page.locator("#main [role=status] > .alert").filter({ hasText: "Deleted image." });
  await expect(deleted).toBeInViewport();
  await expect(deleted).toBeFocused();
  await expect(page.locator("tbody tr").filter({ hasText: imageName })).toHaveCount(0);
});

// As a template manager, I can reach every template's buttons and read every variable without scrolling sideways.
test("mail-tools-tables-fit keeps the template list and the variables in view", async ({ page }) => {
  const longName = `membership-request${"-and-a-very-long-ending".repeat(3)}`;
  await loginViaForm(page, "admin", "admin-password");
  await page.route("**/api/v1/email-tools/templates/detail", async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    json.templates[0].name = longName;
    await route.fulfill({ response, json });
  });
  await page.route("**/api/v1/email-tools/templates/new/editor", async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    json.compose.available_variables.push({ name: "membership_committee_contact_address", example: `https://example.org/${"x".repeat(80)}` });
    await route.fulfill({ response, json });
  });

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/email-tools/templates/");
  const row = rowForTemplate(page, longName);
  await expect(row.getByRole("button", { name: "Delete", exact: true })).toBeAttached();
  await expectNoSidewaysScroll(page);

  for (const width of [390, 1024, 1280]) {
    await page.setViewportSize({ width, height: 844 });
    await page.goto("/email-tools/templates/new/");
    const variables = page.getByRole("group", { name: "Available variables" });
    await expect(variables.getByRole("row").nth(1)).toBeVisible();
    expect(await variables.evaluate((box) => box.scrollWidth - box.clientWidth), `variables at ${width}px`).toBeLessThanOrEqual(0);
  }
});