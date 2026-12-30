import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

import CodeEditorField from "../../email-tools/CodeEditorField.vue";
import { expectBroughtIntoView, watchScroll } from "../../shared/__tests__/confirmationSupport";
import ElectionCredentialResendControls from "../ElectionCredentialResendControls.vue";
import type { ElectionCredentialResendBootstrap, ElectionMailProgress } from "../types";

const bootstrap: ElectionCredentialResendBootstrap = {
  sendMailCredentialsApiUrl: "/api/v1/elections/1/send-mail-credentials",
  credentialEmailTemplateApiUrl: "/api/v1/elections/1/credential-email-template",
  credentialEmailPreviewUrl: "/elections/1/email/render-preview/",
  templateSaveUrlTemplate: "/api/v1/email-tools/templates/__template_id__/edit",
  templateSaveAsUrl: "/api/v1/email-tools/templates/create",
  reminderProgressApiUrl: "/api/v1/elections/1/mail-progress?kind=reminder",
  electionStatus: "open",
  endDatetime: "2027-01-14T18:00:00+00:00",
  canEditSystemTemplates: true,
  eligibleUsernames: ["alice", "bob"],
};
// Emailing everyone at once is offered once voting is over.
const counted: ElectionCredentialResendBootstrap = { ...bootstrap, electionStatus: "tallied" };

const invitationEmail = {
  kind: "invitation",
  template_id: 10,
  subject: "Your voting credential for {{ election_name }}",
  html_content: "<p>Hi {{ first_name }}, your credential is {{ credential_public_id }}.</p>",
  text_content: "Hi {{ first_name }}, your credential is {{ credential_public_id }}.",
};
const reminderEmail = {
  kind: "reminder",
  template_id: 12,
  subject: "Vote soon",
  html_content: "<p>Vote with {{ credential_public_id }}.</p>",
  text_content: "Vote with {{ credential_public_id }}.",
};
const resultsEmail = {
  kind: "results",
  template_id: 13,
  subject: "Results",
  html_content: "<p>Counted.</p>",
  text_content: "Counted.",
};

const templatePayload = {
  subject: "Your voting credential for {{ election_name }}",
  html_content: "<p>Hi {{ first_name }}, your credential is {{ credential_public_id }}.</p>",
  text_content: "Hi {{ first_name }}, your credential is {{ credential_public_id }}.",
  variables: [
    { name: "first_name", example: "Jane" },
    { name: "election_name", example: "Board Election" },
    { name: "vote_url", example: "https://example.com/vote/1" },
  ],
  template_options: [
    { id: 10, name: "Default credential email" },
    { id: 11, name: "Custom template" },
  ],
  selected_template_id: 10,
  emails: [invitationEmail, reminderEmail],
};

async function editText(wrapper: VueWrapper): Promise<void> {
  await wrapper.get("[data-testid='edit-email-text']").trigger("click");
}

function sentBody(fetchMock: ReturnType<typeof vi.fn>): Record<string, unknown> {
  const call = fetchMock.mock.calls.find(([url]) => url === bootstrap.sendMailCredentialsApiUrl) as [string, RequestInit];
  return JSON.parse(call[1].body as string) as Record<string, unknown>;
}

function mockTemplateFetch(): ReturnType<typeof vi.fn> {
  return vi.fn((url: string) => {
    if (url.includes("credential-email-template")) {
      return Promise.resolve(new Response(JSON.stringify(templatePayload), { status: 200 }));
    }
    if (url.endsWith("/content")) {
      const uses = { protected: false, can_change: true, membership_types: [], purpose: null };
      return Promise.resolve(new Response(JSON.stringify({ uses }), { status: 200 }));
    }
    return Promise.resolve(new Response(JSON.stringify({ ok: true, message: "Queued voting credential email for 1 recipient.", recipient_count: 1 }), { status: 200 }));
  });
}

describe("ElectionCredentialResendControls", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    document.body.innerHTML = "";
  });

  it("shows 'Send email' labels for closed elections", () => {
    const closedBootstrap: ElectionCredentialResendBootstrap = {
      ...bootstrap,
      electionStatus: "closed",
    };
    const wrapper = mount(ElectionCredentialResendControls, {
      props: { bootstrap: closedBootstrap },
    });

    expect(wrapper.text()).toContain("Send email to all");
    expect(wrapper.text()).toContain("Send email");
    expect(wrapper.text()).not.toContain("Send reminder");
  });

  it("offers no send to everyone while voting is open: the reminder to those left is under Actions", () => {
    const wrapper = mount(ElectionCredentialResendControls, { props: { bootstrap } });

    expect(wrapper.find("[data-testid='send-reminder-all']").exists()).toBe(false);
    expect(wrapper.find("[data-testid='send-reminder-single']").exists()).toBe(true);
  });

  it("says in words why it can't email everyone", () => {
    const wrapper = mount(ElectionCredentialResendControls, {
      props: { bootstrap: { ...bootstrap, electionStatus: "closed", canEditSystemTemplates: false } },
    });

    expect(wrapper.text()).toContain("The results email can be sent once the votes are counted.");
  });

  it("single-user button is disabled when no user is selected", () => {
    const wrapper = mount(ElectionCredentialResendControls, {
      props: { bootstrap },
    });

    const button = wrapper.find<HTMLButtonElement>("[data-testid='send-reminder-single']");
    expect(button.exists()).toBe(true);
    expect(button.attributes("disabled")).toBeDefined();
    expect(button.element.parentElement?.getAttribute("title")).toBe("Select a voter first.");
  });

  it("resend-all button is disabled when there are no eligible usernames", () => {
    const emptyBootstrap: ElectionCredentialResendBootstrap = {
      ...counted,
      eligibleUsernames: [],
    };

    const wrapper = mount(ElectionCredentialResendControls, {
      props: { bootstrap: emptyBootstrap },
    });

    const button = wrapper.find<HTMLButtonElement>("[data-testid='send-reminder-all']");
    expect(button.attributes("disabled")).toBeDefined();
    expect(button.element.parentElement?.getAttribute("title")).toBe("There are no eligible voters to email.");
  });

  it("reports a template the server refused to load instead of loading forever", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response(JSON.stringify({ ok: false, error: "Server error" }), { status: 500 }))));

    const wrapper = mount(ElectionCredentialResendControls, {
      props: { bootstrap: counted },
    });

    await wrapper.find("[data-testid='send-reminder-all']").trigger("click");
    await flushPromises();
    await nextTick();

    expect(wrapper.text()).toContain("Unable to load the email template right now.");
    expect(wrapper.text()).not.toContain("Loading template...");
  });

  it("opens a compose modal for all voters when clicking send-reminder-all", async () => {
    const fetchMock = mockTemplateFetch();
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(ElectionCredentialResendControls, {
      props: { bootstrap: counted },
    });

    await wrapper.find("[data-testid='send-reminder-all']").trigger("click");
    await flushPromises();
    await nextTick();

    expect(wrapper.find(".modal").exists()).toBe(true);
    expect(wrapper.text()).toContain("Send email to all 2 eligible voters");
  });

  it("gives the end it names the viewer's own time as a tooltip", async () => {
    vi.stubEnv("TZ", "Europe/Berlin");
    vi.stubGlobal("fetch", mockTemplateFetch());
    const wrapper = mount(ElectionCredentialResendControls, { props: { bootstrap } });

    await wrapper.get("#resend-credential-username").setValue("alice");
    await wrapper.find("[data-testid='send-reminder-single']").trigger("click");
    await flushPromises();
    await nextTick();

    const end =wrapper.findAll("dd").find((value) => value.text() === "Jan 14, 2027, 18:00 UTC");
    expect(end?.attributes("title")).toBe("19:00 your time (Europe/Berlin)");
    vi.unstubAllEnvs();
  });

  it("sends credentials with edited template content on confirm", async () => {
    const fetchMock = mockTemplateFetch();
    vi.stubGlobal("fetch", fetchMock);

    const scroll = watchScroll();
    const wrapper = mount(ElectionCredentialResendControls, {
      attachTo: document.body,
      props: { bootstrap },
    });

    await wrapper.get("#resend-credential-username").setValue("alice");
    await wrapper.find("[data-testid='send-reminder-single']").trigger("click");
    await flushPromises();
    await nextTick();

    // Edit the subject via the ComposeCard input
    await editText(wrapper);
    await wrapper.find<HTMLInputElement>('input[name="subject"]').setValue("Custom subject");

    // Click send
    await wrapper.find("[data-testid='send-credentials-confirm']").trigger("click");
    await flushPromises();
    await nextTick();

    // Should have made the send call with custom template content
    const sendCall = fetchMock.mock.calls.find(
      (call: unknown[]) => typeof call[0] === "string" && call[0].includes("send-mail-credentials"),
    ) as [string, RequestInit] | undefined;
    expect(sendCall).toBeDefined();

    const body = JSON.parse(sendCall![1].body as string) as Record<string, string>;
    expect(body.username).toBe("alice");
    expect(body.subject_template).toBe("Custom subject");
    // While voting is open the reminder is offered first.
    expect(body.html_template).toBe(reminderEmail.html_content);
    expect(body.text_template).toBe(reminderEmail.text_content);

    // Modal should close, success message shown
    expect(wrapper.find(".modal").exists()).toBe(false);
    expect(wrapper.text()).toContain("Queued voting credential email for 1 recipient.");
    expectBroughtIntoView(wrapper.get(".alert-success").element, scroll);
    wrapper.unmount();
  });

  it("reports background progress when reminding every eligible voter", async () => {
    const running: ElectionMailProgress = {
      state: "running", total: 260, processed: 40, emailed: 40, skipped: 0, failures: 0,
      delivered: 0, pending_delivery: 0, delivery_failed: 0, message: "",
    };
    const done: ElectionMailProgress = { ...running, state: "done", processed: 260, emailed: 258, skipped: 2 };
    const fetchMock = vi.fn((url: string) => {
      if (url.includes("credential-email-template")) {
        return Promise.resolve(new Response(JSON.stringify(templatePayload), { status: 200 }));
      }
      if (url.includes("mail-progress")) {
        return Promise.resolve(new Response(JSON.stringify({ ok: true, mail_progress: done }), { status: 200 }));
      }
      return Promise.resolve(new Response(
        JSON.stringify({ ok: true, message: "Sending voting credential emails to 260 recipients.", recipient_count: 260, mail_progress: running }),
        { status: 200 },
      ));
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(ElectionCredentialResendControls, { props: { bootstrap: counted } });

    await wrapper.find("[data-testid='send-reminder-all']").trigger("click");
    await flushPromises();
    await nextTick();
    await wrapper.find("[data-testid='send-credentials-confirm']").trigger("click");
    await flushPromises();
    await nextTick();

    expect(wrapper.get("[data-mail-progress-counts]").text()).toContain("40 of 260 emails queued");
    expect(wrapper.get(".modal-title").text()).toBe("Sending emails...");
    // Both send buttons stay disabled until the run is acknowledged.
    expect(wrapper.find("[data-testid='send-reminder-all']").attributes("disabled")).toBeDefined();
    expect(wrapper.find("[data-testid='send-reminder-single']").attributes("disabled")).toBeDefined();
  });

  it("summarizes the run once the operator acknowledges it", async () => {
    const done: ElectionMailProgress = {
      state: "done", total: 260, processed: 260, emailed: 258, skipped: 2, failures: 0,
      delivered: 0, pending_delivery: 0, delivery_failed: 0, message: "",
    };
    const fetchMock = vi.fn((url: string) => {
      if (url.includes("credential-email-template")) {
        return Promise.resolve(new Response(JSON.stringify(templatePayload), { status: 200 }));
      }
      return Promise.resolve(new Response(
        JSON.stringify({ ok: true, message: "Sending voting credential emails to 260 recipients.", recipient_count: 260, mail_progress: done }),
        { status: 200 },
      ));
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(ElectionCredentialResendControls, { props: { bootstrap: counted } });

    await wrapper.find("[data-testid='send-reminder-all']").trigger("click");
    await flushPromises();
    await nextTick();
    await wrapper.find("[data-testid='send-credentials-confirm']").trigger("click");
    await flushPromises();
    await nextTick();

    expect(wrapper.get(".modal-title").text()).toBe("Emails queued");
    expect(wrapper.get("[data-mail-progress-counts]").text()).toContain("2 skipped");

    await wrapper.find("[data-mail-progress-continue]").trigger("click");
    await nextTick();

    expect(wrapper.find("[data-mail-progress-counts]").exists()).toBe(false);
    expect(wrapper.text()).toContain("Queued email for 258 recipients.");
    expect(wrapper.find("[data-testid='send-reminder-all']").attributes("disabled")).toBeUndefined();
  });

  async function acknowledgeBulkRun(finalProgress: ElectionMailProgress): Promise<ReturnType<typeof mount>> {
    vi.stubGlobal("fetch", vi.fn((url: string) => {
      if (url.includes("credential-email-template")) {
        return Promise.resolve(new Response(JSON.stringify(templatePayload), { status: 200 }));
      }
      return Promise.resolve(new Response(
        JSON.stringify({ ok: true, message: "Sending voting credential emails to 260 recipients.", recipient_count: 260, mail_progress: finalProgress }),
        { status: 200 },
      ));
    }));
    const wrapper = mount(ElectionCredentialResendControls, { props: { bootstrap: counted } });
    await wrapper.find("[data-testid='send-reminder-all']").trigger("click");
    await flushPromises();
    await nextTick();
    await wrapper.find("[data-testid='send-credentials-confirm']").trigger("click");
    await flushPromises();
    await nextTick();
    await wrapper.find("[data-mail-progress-continue]").trigger("click");
    await nextTick();
    return wrapper;
  }

  it("keeps the failures in the run summary instead of reporting plain success", async () => {
    const wrapper = await acknowledgeBulkRun({
      state: "done", total: 260, processed: 260, emailed: 255, skipped: 2, failures: 3,
      delivered: 0, pending_delivery: 0, delivery_failed: 0, message: "",
    });

    expect(wrapper.find(".alert-success").exists()).toBe(false);
    const warning = wrapper.get(".alert-warning").text();
    expect(warning).toContain("Queued email for 255 recipients.");
    expect(warning).toContain("Failed to queue 3 emails.");
  });

  it("keeps failed deliveries in the run summary and says what is still waiting", async () => {
    const wrapper = await acknowledgeBulkRun({
      state: "done", total: 260, processed: 260, emailed: 260, skipped: 0, failures: 0,
      delivered: 200, pending_delivery: 55, delivery_failed: 5, message: "",
    });

    expect(wrapper.find(".alert-success").exists()).toBe(false);
    const warning = wrapper.get(".alert-warning").text();
    expect(warning).toContain("Queued email for 260 recipients (200 delivered · 55 waiting for delivery).");
    expect(warning).toContain("5 queued emails could not be delivered and will not be retried.");
    expect(warning).not.toMatch(/\bsent\b/i);
  });

  it("reports a run that stopped early as incomplete", async () => {
    const wrapper = await acknowledgeBulkRun({
      state: "stalled", total: 260, processed: 120, emailed: 120, skipped: 0, failures: 0,
      delivered: 0, pending_delivery: 0, delivery_failed: 0,
      message: "Email delivery stopped before it finished. Some recipients were not emailed.",
    });

    expect(wrapper.find(".alert-success").exists()).toBe(false);
    expect(wrapper.get(".alert-warning").text()).toContain("Email delivery stopped before it finished.");
  });

  async function openBulkSend(sendAnswer: () => Response, overrides: Partial<ElectionCredentialResendBootstrap> = {}) {
    const fetchMock = vi.fn(async (url: string) => {
      if (url.includes("credential-email-template")) {
        return new Response(JSON.stringify(templatePayload));
      }
      if (url.includes("render-preview")) {
        return new Response(JSON.stringify({ subject: "", html: "", text: "" }));
      }
      return sendAnswer();
    });
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(ElectionCredentialResendControls, { props: { bootstrap: { ...counted, ...overrides } } });
    await wrapper.find("[data-testid='send-reminder-all']").trigger("click");
    await flushPromises();
    const sends = () => fetchMock.mock.calls.filter(([url]) => url === bootstrap.sendMailCredentialsApiUrl);
    return { wrapper, sends };
  }

  it("keeps the dialog and says why when the server refuses the send", async () => {
    const { wrapper } = await openBulkSend(() => new Response(JSON.stringify({ ok: false, error: "A delivery is already running." }), { status: 409 }));

    await wrapper.get("[data-testid='send-credentials-confirm']").trigger("click");
    await flushPromises();

    expect(wrapper.get(".modal .alert-danger").text()).toBe("A delivery is already running.");
    expect(wrapper.find(".alert-success").exists()).toBe(false);
    expect(wrapper.get("[data-testid='send-credentials-confirm']").attributes("disabled")).toBeUndefined();
  });

  it("sends once however often the button is pressed", async () => {
    const { wrapper, sends } = await openBulkSend(() => new Response(JSON.stringify({ ok: true, message: "Queued." })));
    const button = wrapper.get("[data-testid='send-credentials-confirm']").element as HTMLButtonElement;

    // Twice before Vue has disabled the button.
    button.click();
    button.click();
    await flushPromises();

    expect(sends()).toHaveLength(1);
  });

  it("words a counted election's run as emails, not credential reminders", async () => {
    const { wrapper } = await openBulkSend(() => new Response(JSON.stringify({
      ok: true,
      message: "Sending",
      mail_progress: { state: "done", total: 1, processed: 1, emailed: 1, skipped: 0, failures: 0, delivered: 0, pending_delivery: 0, delivery_failed: 0 },
    })));
    expect(wrapper.get(".modal-title").text()).toBe("Send email to all 2 eligible voters");

    await wrapper.get("[data-testid='send-credentials-confirm']").trigger("click");
    await flushPromises();
    expect(wrapper.get(".modal-title").text()).toBe("Emails queued");
    expect(wrapper.get("[data-mail-progress-counts]").text()).not.toContain("credential");
    await wrapper.get("[data-mail-progress-continue]").trigger("click");

    expect(wrapper.get(".alert-success").text()).toBe("Queued email for 1 recipient.");
  });

  it("closes the progress dialog once the server no longer tracks the run", async () => {
    vi.useFakeTimers();
    const running = { state: "running", total: 2, processed: 1, emailed: 1, skipped: 0, failures: 0, delivered: 0, pending_delivery: 0, delivery_failed: 0 };
    let polls = false;
    const { wrapper } = await openBulkSend(() => {
      const answer = new Response(JSON.stringify({ ok: true, message: "Sending", mail_progress: polls ? null : running }));
      polls = true;
      return answer;
    });
    await wrapper.get("[data-testid='send-credentials-confirm']").trigger("click");
    await vi.advanceTimersByTimeAsync(0);
    expect(wrapper.find("[data-mail-progress-counts]").exists()).toBe(true);

    // The progress URL is answered by the same stub: a null record.
    await vi.advanceTimersByTimeAsync(1000);

    expect(wrapper.find("[data-mail-progress-counts]").exists()).toBe(false);
    expect(wrapper.text()).toContain("Queued email for 1 recipient.");
    vi.useRealTimers();
  });

  it("enables the single send for a voter picked through select2", async () => {
    let change: () => void = () => {};
    let picked = "";
    const jquery = Object.assign(
      () => ({ select2: () => {}, val: () => picked, on: (_events: string, handler: () => void) => { change = handler; } }),
      { fn: { select2: () => {} } },
    );
    vi.stubGlobal("jQuery", jquery);
    const wrapper = mount(ElectionCredentialResendControls, { props: { bootstrap } });
    await flushPromises();
    const button = () => wrapper.get("[data-testid='send-reminder-single']");

    picked = "bob";
    change();
    await nextTick();
    expect(button().attributes("disabled")).toBeUndefined();

    picked = "";
    change();
    await nextTick();
    expect(button().attributes("disabled")).toBeDefined();
  });

  it("sends the chosen email as stored, to a manager who can't write one", async () => {
    const fetchMock = mockTemplateFetch();
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(ElectionCredentialResendControls, {
      props: { bootstrap: { ...counted, canEditSystemTemplates: false } },
    });
    await wrapper.get("[data-testid='send-reminder-all']").trigger("click");
    await flushPromises();

    expect(wrapper.find('input[name="subject"]').exists()).toBe(false);
    expect(wrapper.find("[data-testid='edit-email-text']").exists()).toBe(false);
    const choice = wrapper.get<HTMLSelectElement>("[data-testid='voter-email-kind']");
    expect(choice.findAll("option").map((option) => option.text())).toEqual(["Voting invitation", "Voting reminder"]);

    await choice.setValue("invitation");
    await wrapper.get("[data-testid='send-credentials-confirm']").trigger("click");
    await flushPromises();

    expect(sentBody(fetchMock)).toMatchObject({
      email_template_id: invitationEmail.template_id,
      subject_template: invitationEmail.subject,
      html_template: invitationEmail.html_content,
      text_template: invitationEmail.text_content,
    });
  });

  it("offers only the results email once the votes are counted", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ...templatePayload, emails: [resultsEmail] }))));
    const wrapper = mount(ElectionCredentialResendControls, {
      props: { bootstrap: { ...bootstrap, electionStatus: "tallied", canEditSystemTemplates: false } },
    });
    await wrapper.get("[data-testid='send-reminder-all']").trigger("click");
    await flushPromises();

    expect(wrapper.find("[data-testid='voter-email-kind']").exists()).toBe(false);
    expect(wrapper.get(".modal dd").text()).toBe("Results");
    expect(wrapper.get(".modal p").text()).toBe("Each gets their own email. It carries no credential.");
  });

  it("emails nobody between the close and the count, unless the manager writes the text", async () => {
    const closed = { ...bootstrap, electionStatus: "closed" };
    const limited = mount(ElectionCredentialResendControls, {
      props: { bootstrap: { ...closed, canEditSystemTemplates: false } },
    });
    const button = limited.get("[data-testid='send-reminder-all']");
    expect(button.attributes("disabled")).toBeDefined();
    expect(button.element.parentElement?.getAttribute("title")).toBe("The results email can be sent once the votes are counted.");

    const fetchMock = vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes("credential-email-template") ? { ...templatePayload, emails: [] } : { ok: true, message: "Queued." },
    )));
    vi.stubGlobal("fetch", fetchMock);
    const writer = mount(ElectionCredentialResendControls, { props: { bootstrap: closed } });
    await writer.get("[data-testid='send-reminder-all']").trigger("click");
    await flushPromises();

    // The editor is open straight away and empty: the invitation would be refused after the close.
    const subject = writer.get<HTMLInputElement>('input[name="subject"]');
    expect(subject.element.value).toBe("");
    const confirm = writer.get("[data-testid='send-credentials-confirm']");
    expect(confirm.attributes("disabled")).toBeDefined();

    await subject.setValue("Counting soon");
    const textEditor = writer.findAllComponents(CodeEditorField).find((field) => field.props("name") === "text_content")!;
    textEditor.vm.$emit("update:modelValue", "The votes are being counted.");
    await nextTick();
    await confirm.trigger("click");
    await flushPromises();
    expect(sentBody(fetchMock)).toMatchObject({ email_template_id: null, subject_template: "Counting soon" });
  });

  it("closes the modal without sending when cancel is clicked", async () => {
    const fetchMock = mockTemplateFetch();
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(ElectionCredentialResendControls, {
      props: { bootstrap },
    });

    await wrapper.get("#resend-credential-username").setValue("alice");
    await wrapper.find("[data-testid='send-reminder-single']").trigger("click");
    await flushPromises();
    await nextTick();

    expect(wrapper.find(".modal").exists()).toBe(true);

    await wrapper.find("[data-testid='send-credentials-cancel']").trigger("click");
    await nextTick();

    expect(wrapper.find(".modal").exists()).toBe(false);

    // Only the template fetch should have been made, not a send
    const sendCalls = fetchMock.mock.calls.filter(
      (call: unknown[]) => typeof call[0] === "string" && call[0].includes("send-mail-credentials"),
    );
    expect(sendCalls).toHaveLength(0);
  });

  it("asks before Save overwrites the shared template, like the other compose pages", async () => {
    const fetchMock = mockTemplateFetch();
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(ElectionCredentialResendControls, {
      props: { bootstrap: counted },
      attachTo: document.body,
    });
    await wrapper.find("[data-testid='send-reminder-all']").trigger("click");
    await flushPromises();
    await nextTick();

    await editText(wrapper);
    // The reminder is chosen first; Save writes to its template.
    await wrapper.get('[data-compose-action="save"]').trigger("click");
    await flushPromises();

    const savedSelectedTemplate = () => fetchMock.mock.calls.some(([url]) => String(url) === "/api/v1/email-tools/templates/12/edit");
    // The dialog opens over the compose modal.
    const confirm = [...document.body.querySelectorAll<HTMLElement>(".modal")].at(-1)!;
    expect(confirm.textContent).toContain("Save changes to");
    expect(savedSelectedTemplate()).toBe(false);

    [...confirm.querySelectorAll("button")].find((button) => button.textContent?.trim() === "Save")!.click();
    await flushPromises();

    expect(savedSelectedTemplate()).toBe(true);
    wrapper.unmount();
  });

  it("offers no template saving to an election manager without the send-mail permission", async () => {
    vi.stubGlobal("fetch", mockTemplateFetch());

    const wrapper = mount(ElectionCredentialResendControls, {
      props: { bootstrap: { ...counted, templateSaveUrlTemplate: null, templateSaveAsUrl: null } },
    });
    await wrapper.find("[data-testid='send-reminder-all']").trigger("click");
    await flushPromises();
    await nextTick();
    await editText(wrapper);

    expect(wrapper.find('select[name="email_template_id"]').exists()).toBe(true);
    expect(wrapper.find("[data-compose-action]:not([data-compose-action='copy-html-to-text'])").exists()).toBe(false);
  });

  it("previews the voter being emailed and closes only the Save as dialog on Escape", async () => {
    const fetchMock = mockTemplateFetch();
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(ElectionCredentialResendControls, { props: { bootstrap }, attachTo: document.body });

    await wrapper.get("#resend-credential-username").setValue("bob");
    await wrapper.find("[data-testid='send-reminder-single']").trigger("click");
    await flushPromises();

    const previewCall = fetchMock.mock.calls.find(([url]) => String(url).startsWith(bootstrap.credentialEmailPreviewUrl)) as [string, RequestInit];
    expect(previewCall[0]).toBe(`${bootstrap.credentialEmailPreviewUrl}?preview_username=bob`);
    expect((previewCall[1].body as FormData).get("preview_username")).toBe("bob");

    await editText(wrapper);
    await wrapper.get('[data-compose-action="save-as"]').trigger("click");
    expect(document.body.querySelectorAll(".modal")).toHaveLength(2);
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    await flushPromises();

    expect(document.body.querySelectorAll(".modal")).toHaveLength(1);
    expect(wrapper.text()).toContain("Send credential reminder to bob");
    wrapper.unmount();
  });
});