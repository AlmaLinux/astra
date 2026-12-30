import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import AccountInvitationsUploadPage from "../AccountInvitationsUploadPage.vue";
import type { AccountInvitationsUploadBootstrap } from "../types";

const bootstrap: AccountInvitationsUploadBootstrap = {
  uploadApiUrl: "/api/v1/membership/invitations/upload",
  sendApiUrl: "/api/v1/membership/invitations/send",
};

const previewPayload = {
  ok: true,
  rows: [
    { email: "new@example.com", full_name: "New Person", note: "Hi", status: "new", reason: "", freeipa_usernames: [] },
    { email: "again@example.com", full_name: "", note: "", status: "resend", reason: "", freeipa_usernames: [] },
    {
      email: "taken@example.com",
      full_name: "",
      note: "",
      status: "existing",
      reason: "has_account",
      freeipa_usernames: ["taken1", "taken2"],
    },
    { email: "not-an-email", full_name: "", note: "", status: "invalid", reason: "invalid_email", freeipa_usernames: [] },
    { email: "new@example.com", full_name: "", note: "", status: "duplicate", reason: "duplicate_email", freeipa_usernames: [] },
  ],
  counts: { new: 1, resend: 1, existing: 1, invalid: 1, duplicate: 1 },
  email_templates: [
    { name: "account-invite", description: "" },
    { name: "account-invite-alt", description: "Alternate wording" },
  ],
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

async function uploadCsv(wrapper: VueWrapper): Promise<void> {
  const input = wrapper.get<HTMLInputElement>('input[type="file"][name="csv_file"]');
  const file = new File(["email\nnew@example.com\n"], "invites.csv", { type: "text/csv" });
  Object.defineProperty(input.element, "files", { value: [file] });
  await wrapper.get("form[data-test='upload-form']").trigger("submit");
  await flushPromises();
}

describe("AccountInvitationsUploadPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("uploads the CSV to the API and shows the classified preview", async () => {
    const fetchMock = vi.fn(async () => jsonResponse(previewPayload));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(AccountInvitationsUploadPage, { props: { bootstrap } });

    await uploadCsv(wrapper);

    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe(bootstrap.uploadApiUrl);
    expect(init.method).toBe("POST");
    expect((init.body as FormData).get("csv_file")).toBeInstanceOf(File);

    const counts = wrapper.get("[data-test='preview-counts']").text();
    expect(counts).toContain("New: 1");
    expect(counts).toContain("Resend: 1");
    expect(counts).toContain("Existing: 1");
    expect(counts).toContain("Invalid: 1");
    expect(counts).toContain("Duplicates: 1");

    const rows = wrapper.findAll("tbody tr");
    expect(rows).toHaveLength(5);
    expect(rows[0].text()).toContain("New invite");
    expect(rows[1].text()).toContain("Resend");
    expect(rows[2].text()).toContain("Already exists (multiple matches)");
    expect(rows[2].get("a[href='/user/taken2/']").text()).toBe("taken2");
    expect(rows[3].text()).toContain("Invalid");
    expect(rows[3].text()).toContain("Invalid email");
    expect(rows[4].text()).toContain("Duplicate email in upload");
    expect(wrapper.find("form[data-test='upload-form']").exists()).toBe(false);
  });

  it("posts nothing until a CSV file is chosen", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(AccountInvitationsUploadPage, { props: { bootstrap } });

    await wrapper.get("form[data-test='upload-form']").trigger("submit");
    await flushPromises();

    expect(fetchMock).not.toHaveBeenCalled();
    expect(wrapper.get('input[name="csv_file"]').classes()).toContain("is-invalid");
    expect(wrapper.get("label[for='id_csv_file']").text()).toContain("Required");
  });

  it("marks the file again when its replacement is refused too", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse({ ok: false, errors: { csv_file: ["CSV file must be UTF-8 encoded."] } }, 400)));
    const wrapper = mount(AccountInvitationsUploadPage, { props: { bootstrap } });
    await uploadCsv(wrapper);
    const input = wrapper.get('input[name="csv_file"]');

    await input.trigger("change");
    expect(input.classes()).not.toContain("is-invalid");
    await wrapper.get("form[data-test='upload-form']").trigger("submit");
    await flushPromises();

    expect(input.classes()).toContain("is-invalid");
  });

  it("says why an upload was refused when no field is to blame", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse({ ok: false, error: "Permission denied." }, 403)));
    const wrapper = mount(AccountInvitationsUploadPage, { props: { bootstrap } });

    await uploadCsv(wrapper);

    expect(wrapper.get('[role="alert"]').text()).toBe("Permission denied.");
    expect(wrapper.find("[data-test='upload-form']").exists()).toBe(true);
  });

  it("says that a file with only a header has no rows", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse({
      ...previewPayload,
      rows: [],
      counts: { new: 0, resend: 0, existing: 0, invalid: 0, duplicate: 0 },
    })));
    const wrapper = mount(AccountInvitationsUploadPage, { props: { bootstrap } });

    await uploadCsv(wrapper);

    expect(wrapper.text()).toContain("No rows parsed.");
  });

  const missingColumn = {
    ok: false,
    missing_column: { found: ["<b>name</b>", "phone"], required: ["email"], optional: ["full_name", "note"] },
  };

  it("says which columns a file without email has and needs, and takes another file", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(missingColumn, 400)));
    const wrapper = mount(AccountInvitationsUploadPage, { props: { bootstrap }, attachTo: document.body });
    await uploadCsv(wrapper);

    const alert = wrapper.get('[role="alert"]');
    expect(alert.text()).toContain('This file has no "email" column.');
    // The headings come from the file, so they are shown as text, never as markup.
    expect(alert.text()).toContain("Found: <b>name</b>, phone. Needed: email. Optional: full_name, note.");
    expect(wrapper.get("form[data-test='upload-form']").isVisible()).toBe(false);

    const input = wrapper.get<HTMLInputElement>('input[type="file"]').element;
    const chooser = vi.spyOn(input, "click");
    await wrapper.findAll("button").find((button) => button.text() === "Choose another file")!.trigger("click");

    expect(chooser).toHaveBeenCalledOnce();
    expect(wrapper.find('[role="alert"]').exists()).toBe(false);
    expect(wrapper.get("form[data-test='upload-form']").isVisible()).toBe(true);
    wrapper.unmount();
  });

  it("offers an example file with the columns the upload reads and invented people", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(missingColumn, 400)));
    const saved: Array<{ name: string; blob: Blob }> = [];
    let lastBlob: Blob | null = null;
    vi.stubGlobal("URL", Object.assign(URL, {
      createObjectURL: (blob: Blob) => { lastBlob = blob; return "blob:example"; },
      revokeObjectURL: () => undefined,
    }));
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      saved.push({ name: this.download, blob: lastBlob! });
    });
    const wrapper = mount(AccountInvitationsUploadPage, { props: { bootstrap } });
    await uploadCsv(wrapper);

    await wrapper.findAll("button").find((button) => button.text() === "Download an example")!.trigger("click");

    expect(saved.map((file) => file.name)).toEqual(["invitations-example.csv"]);
    const lines = (await saved[0].blob.text()).trim().split("\n");
    expect(lines[0]).toBe('"email","full_name","note"');
    // Reserved domains only, so sending the example by mistake reaches nobody.
    expect(lines.slice(1).every((line) => /^"[^"@]+@example\.(com|org)",/.test(line))).toBe(true);
    expect(lines.length).toBeGreaterThan(1);
  });

  it("offers no send button when the file has nobody to send to", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse({
      ...previewPayload,
      rows: previewPayload.rows.slice(2),
      counts: { new: 0, resend: 0, existing: 1, invalid: 1, duplicate: 1 },
    })));
    const wrapper = mount(AccountInvitationsUploadPage, { props: { bootstrap } });

    await uploadCsv(wrapper);

    expect(wrapper.find("[data-test='open-send-modal']").exists()).toBe(false);
    expect(wrapper.find("[data-test='upload-another']").exists()).toBe(true);
  });

  it("shows CSV validation errors on the file field", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse({ ok: false, errors: { csv_file: ["CSV file must be UTF-8 encoded."] } }, 400)));
    const wrapper = mount(AccountInvitationsUploadPage, { props: { bootstrap } });

    await uploadCsv(wrapper);

    expect(wrapper.get('input[name="csv_file"]').classes()).toContain("is-invalid");
    expect(wrapper.get(".invalid-feedback").text()).toBe("CSV file must be UTF-8 encoded.");
    expect(wrapper.find("[data-test='preview-counts']").exists()).toBe(false);
  });

  it("confirms in a modal, sends with the chosen template, and reports the counts", async () => {
    const fetchMock = vi.fn(async (url: unknown) =>
      String(url) === bootstrap.uploadApiUrl
        ? jsonResponse(previewPayload)
        : jsonResponse({
            ok: true,
            queued: 2,
            existing: 1,
            invalid: 1,
            duplicate: 1,
            skipped_org_linked: 0,
            config_error: 0,
            failed: 1,
          }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(AccountInvitationsUploadPage, { props: { bootstrap } });
    await uploadCsv(wrapper);

    await wrapper.get("[data-test='open-send-modal']").trigger("click");
    const modal = wrapper.get(".modal");
    expect(modal.text()).toContain("This will queue 2 emails.");
    const options = modal.findAll("option").map((option) => option.text());
    expect(options).toEqual(["account-invite", "account-invite-alt: Alternate wording"]);

    await modal.get("select").setValue("account-invite-alt");
    await modal.get("[data-test='confirm-send']").trigger("click");
    await flushPromises();

    const [url, init] = fetchMock.mock.calls[1] as unknown as [string, RequestInit];
    expect(url).toBe(bootstrap.sendApiUrl);
    expect((init.body as FormData).get("email_template")).toBe("account-invite-alt");

    expect(wrapper.find(".modal").exists()).toBe(false);
    expect(wrapper.get(".alert-success").text()).toBe("Queued 2 invitations.");
    const infos = wrapper.findAll(".alert-info").map((alert) => alert.text());
    expect(infos).toEqual(["Skipped 1 existing account.", "Skipped 1 duplicate row."]);
    const errors = wrapper.findAll(".alert-danger").map((alert) => alert.text());
    expect(errors).toEqual(["Skipped 1 invalid row.", "Failed to queue 1 invitation."]);
    // The server consumed the preview, so the page is ready for the next CSV.
    expect(wrapper.find("[data-test='preview-counts']").exists()).toBe(false);
    expect(wrapper.find("form[data-test='upload-form']").exists()).toBe(true);
  });

  it("sends nothing when the confirmation is cancelled", async () => {
    const fetchMock = vi.fn(async () => jsonResponse(previewPayload));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(AccountInvitationsUploadPage, { props: { bootstrap } });
    await uploadCsv(wrapper);
    await wrapper.get("[data-test='open-send-modal']").trigger("click");

    await wrapper.findAll(".modal button").find((button) => button.text() === "Cancel")!.trigger("click");

    expect(wrapper.find(".modal").exists()).toBe(false);
    expect(fetchMock).toHaveBeenCalledOnce();
    expect(wrapper.find("[data-test='preview-counts']").exists()).toBe(true);
  });

  it("keeps the preview and shows the error when sending is refused", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: unknown) =>
        String(url) === bootstrap.uploadApiUrl
          ? jsonResponse(previewPayload)
          : jsonResponse({ ok: false, error: "Too many send attempts. Try again shortly." }, 429),
      ),
    );
    const wrapper = mount(AccountInvitationsUploadPage, { props: { bootstrap } });
    await uploadCsv(wrapper);

    await wrapper.get("[data-test='open-send-modal']").trigger("click");
    await wrapper.get("[data-test='confirm-send']").trigger("click");
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("Too many send attempts. Try again shortly.");
    expect(wrapper.find("[data-test='preview-counts']").exists()).toBe(true);
  });

  it("goes back to the upload form without sending", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(previewPayload)));
    const wrapper = mount(AccountInvitationsUploadPage, { props: { bootstrap } });
    await uploadCsv(wrapper);

    await wrapper.get("[data-test='upload-another']").trigger("click");

    expect(wrapper.find("form[data-test='upload-form']").exists()).toBe(true);
    expect(wrapper.find("[data-test='preview-counts']").exists()).toBe(false);
  });
});
