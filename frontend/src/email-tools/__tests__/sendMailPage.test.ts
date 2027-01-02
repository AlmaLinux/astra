import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import SendMailForm from "../SendMailForm.vue";
import SendMailPage from "../SendMailPage.vue";
import type { SendMailBootstrap, SendMailPayload } from "../types";

const initialPayload: SendMailPayload = {
  loadErrors: [],
  selectedRecipientMode: "manual",
  actionStatus: "approved",
  hasSavedCsvRecipients: false,
  confirmRecipientThreshold: 100,
  templates: [],
  form: {
    isBound: false,
    nonFieldErrors: [],
    fields: [
      {
        name: "recipient_mode",
        id: "send-mail-recipient-mode",
        widget: "hidden",
        value: "manual",
        required: false,
        disabled: false,
        errors: [],
        attrs: {},
      },
      {
        name: "group_cn",
        id: "id_group_cn",
        widget: "select",
        value: "",
        required: false,
        disabled: false,
        errors: [],
        attrs: { class: "form-select" },
        options: [{ value: "infra", label: "infra" }],
      },
      {
        name: "invitation_action",
        id: "id_invitation_action",
        widget: "hidden",
        value: "",
        required: false,
        disabled: false,
        errors: [],
        attrs: {},
      },
      {
        name: "manual_to",
        id: "id_manual_to",
        widget: "text",
        value: "jim@example.com, bob@example.com",
        required: false,
        disabled: false,
        errors: [],
        attrs: { class: "form-control", placeholder: "clara@example.com, alex@example.com" },
      },
      {
        name: "cc",
        id: "id_cc",
        widget: "text",
        value: "",
        required: false,
        disabled: false,
        errors: [],
        attrs: { class: "form-control" },
      },
      {
        name: "bcc",
        id: "id_bcc",
        widget: "text",
        value: "",
        required: false,
        disabled: false,
        errors: [],
        attrs: { class: "form-control" },
      },
      {
        name: "reply_to",
        id: "id_reply_to",
        widget: "text",
        value: "",
        required: false,
        disabled: false,
        errors: [],
        attrs: { class: "form-control" },
      },
      {
        name: "subject",
        id: "id_subject",
        widget: "text",
        value: "Hello {{ email }}",
        required: false,
        disabled: false,
        errors: [],
        attrs: { class: "form-control" },
      },
      {
        name: "html_content",
        id: "id_html_content",
        widget: "textarea",
        value: "<p>Hello {{ email }}</p>",
        required: false,
        disabled: false,
        errors: [],
        attrs: { class: "form-control", rows: "12", spellcheck: "true" },
      },
      {
        name: "text_content",
        id: "id_text_content",
        widget: "textarea",
        value: "Hello {{ email }}",
        required: false,
        disabled: false,
        errors: [],
        attrs: { class: "form-control", rows: "12", spellcheck: "true" },
      },
    ],
  },
  recipientPreview: {
    variables: [{ name: "email", example: "jim@example.com" }],
    recipientCount: 2,
    firstContext: { email: "jim@example.com" },
    leftOut: [],
    duplicates: [],
    recipients: [],
  },
  compose: {
    selectedTemplateId: null,
    preview: {
      subject: "Hello jim@example.com",
      html: "<p>Hello jim@example.com</p>",
      text: "Hello jim@example.com",
    },
    check: null,
  },
  attachments: [],
};

const bootstrap: SendMailBootstrap = {
  detailUrl: "/api/v1/email-tools/send-mail/detail",
  recipientsUrl: "/api/v1/email-tools/send-mail/recipients",
  sendUrl: "/api/v1/email-tools/send-mail/send",
  previewUrl: "/api/v1/email-tools/send-mail/render-preview",
  templateSaveUrlTemplate: "/api/v1/email-tools/templates/__template_id__/edit",
  templateSaveAsUrl: "/api/v1/email-tools/templates/create",
  attachmentsUploadUrl: "/api/v1/email-tools/send-mail/attachments",
  mailProgressApiUrl: "/api/v1/mail-progress?kind=send_mail",
  mailProgressAckApiUrl: "/api/v1/mail-progress/ack",
  membershipRequestsUrl: "/membership/requests/",
};

type FetchHandler = (url: string, init?: RequestInit) => Response | Promise<Response>;

// Routes the page's requests; delivery progress is polled on load and reports no run unless a test says otherwise.
function stubApi(handlers: Record<string, FetchHandler>) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const handler = handlers[url];
    if (handler) {
      return handler(url, init);
    }
    return new Response(JSON.stringify({ ok: true, mail_progress: null }));
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function callsTo(fetchMock: ReturnType<typeof vi.fn>, url: string): FormData[] {
  return (fetchMock.mock.calls as Array<[string, RequestInit | undefined]>)
    .filter(([calledUrl]) => calledUrl === url)
    .map(([, init]) => init!.body as FormData);
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

/** The form starts a recipient load from a 0 ms timer, which `flushPromises` alone may outrun. */
async function flushRecipientLoad(): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, 0));
  await flushPromises();
}

const loadedRecipients = {
  ok: true,
  recipient_preview: {
    variables: [{ name: "email", example: "ann@example.com" }, { name: "full_name", example: "Ann" }],
    recipient_count: 3,
    first_context: { email: "ann@example.com" },
    left_out: [],
    duplicates: [],
    recipients: [],
  },
};

// The payload of a page whose message and recipients have something to say about them.
function payloadWith(overrides: {
  fields?: Record<string, string>;
  check?: SendMailPayload["compose"]["check"];
  recipientPreview?: Partial<SendMailPayload["recipientPreview"]>;
}): SendMailPayload {
  const payload = structuredClone(initialPayload);
  payload.actionStatus = "";
  for (const [name, value] of Object.entries(overrides.fields ?? {})) {
    const existing = payload.form.fields.find((field) => field.name === name);
    if (existing) {
      existing.value = value;
    } else {
      payload.form.fields.push({ name, id: `id_${name}`, widget: "hidden", value, required: false, disabled: false, errors: [], attrs: {} });
    }
  }
  payload.compose.check = overrides.check ?? null;
  Object.assign(payload.recipientPreview, overrides.recipientPreview);
  return payload;
}

const noCheck = { errors: [], unknown_variables: [], empty_variables: [] };

describe("SendMailPage", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    document.body.innerHTML = "";
  });

  it("loads the form with the page's prefill query from the API and reports what could not be applied", async () => {
    window.history.replaceState(null, "", "/email-tools/send-mail/?type=manual&to=jim@example.com&template=gone");
    const detailUrl = `${bootstrap.detailUrl}?type=manual&to=jim@example.com&template=gone`;
    const fetchMock = stubApi({
      [detailUrl]: () => jsonResponse({
        load_errors: [
          { code: "template_not_found", value: "gone" },
          { code: "attachments", value: "Two attachments have the same file name. Rename one of them." },
        ],
        selected_recipient_mode: initialPayload.selectedRecipientMode,
        action_status: initialPayload.actionStatus,
        has_saved_csv_recipients: false,
        confirm_recipient_threshold: 100,
        templates: [],
        form: { is_bound: false, non_field_errors: [], fields: initialPayload.form.fields },
        recipient_preview: { variables: [], recipient_count: 2, first_context: {}, left_out: [], duplicates: [], recipients: [] },
        compose: { selected_template_id: null, preview: initialPayload.compose.preview },
        attachments: [],
      }),
    });

    const wrapper = mount(SendMailPage, { props: { bootstrap }, attachTo: document.body });
    expect(wrapper.text()).toContain("Loading send mail form...");
    expect(wrapper.find("#send-mail-form").exists()).toBe(false);
    await flushPromises();
    window.history.replaceState(null, "", "/");

    expect(callsTo(fetchMock, detailUrl)).toHaveLength(1);
    expect(wrapper.findAll(".alert-danger").map((alert) => alert.text())).toEqual([
      'Email template not found: "gone".',
      "Two attachments have the same file name. Rename one of them.",
    ]);
    expect(wrapper.get("#send-mail-form").attributes("action")).toBeUndefined();
    expect(wrapper.get("#send-mail-recipient-mode").element).toHaveProperty("value", "manual");
    expect(wrapper.text()).toContain("2 recipients.");
    expect(wrapper.get("#send-mail-recipient-count").text()).toBe("2");
    expect(wrapper.get("iframe[title='Rendered HTML preview']").attributes("srcdoc")).toContain("<p>Hello jim@example.com</p>");
    expect(wrapper.get<HTMLInputElement>("#id_subject").element.value).toBe("Hello {{ email }}");
    expect(wrapper.find('form[action="#"]').exists()).toBe(false);
  });

  it("says so when the form cannot be loaded", async () => {
    stubApi({ [bootstrap.detailUrl]: () => jsonResponse({ ok: false, error: "Permission denied." }, 403) });

    const wrapper = mount(SendMailPage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("Unable to load the send mail form right now.");
    expect(wrapper.find("#send-mail-form").exists()).toBe(false);
  });

  it("loads recipients through the API as manual addresses are typed", async () => {
    vi.useFakeTimers();
    const fetchMock = stubApi({
      [bootstrap.recipientsUrl]: () => jsonResponse(loadedRecipients),
      [bootstrap.previewUrl]: () => jsonResponse({ subject: "", html: "<p>Hi Ann</p>", text: "Hi Ann" }),
    });

    const wrapper = mount(SendMailForm, { props: { bootstrap, payload: initialPayload }, attachTo: document.body });
    await wrapper.get("#id_manual_to").setValue("ann@example.com, ben@example.com, cat@example.com");
    await vi.advanceTimersByTimeAsync(500);
    await vi.advanceTimersByTimeAsync(50);

    const [body] = callsTo(fetchMock, bootstrap.recipientsUrl);
    expect(body!.get("recipient_mode")).toBe("manual");
    expect(body!.get("manual_to")).toBe("ann@example.com, ben@example.com, cat@example.com");
    expect(wrapper.get("#send-mail-recipient-count").text()).toBe("3");
    expect(wrapper.get("#send-mail-send-count").text()).toBe("3");
    expect(wrapper.text()).toContain("{{ full_name }}");
    // The new recipients' variables change the first recipient's preview, whatever the content.
    const [previewBody] = callsTo(fetchMock, bootstrap.previewUrl);
    expect(previewBody!.get("subject")).toBe("Hello {{ email }}");
    expect(wrapper.get("iframe[title='Rendered HTML preview']").attributes("srcdoc")).toContain("<p>Hi Ann</p>");
  });

  it("sends the compose card's content with the recipients", async () => {
    const fetchMock = stubApi({ [bootstrap.sendUrl]: () => jsonResponse({ ok: true, sent: 2 }) });
    const wrapper = mount(SendMailForm, { props: { bootstrap, payload: initialPayload }, attachTo: document.body });
    await wrapper.get("#id_subject").setValue("Typed subject");

    await wrapper.get("#send-mail-send-btn").trigger("click");
    await wrapper.get("#send-mail-send-confirm-btn").trigger("click");
    await flushPromises();

    const [sent] = callsTo(fetchMock, bootstrap.sendUrl);
    expect(sent!.get("subject")).toBe("Typed subject");
    expect(sent!.get("html_content")).toBe("<p>Hello {{ email }}</p>");
    expect(sent!.get("text_content")).toBe("Hello {{ email }}");
  });

  it("loads the typed addresses and names the one left out", async () => {
    vi.useFakeTimers();
    const fetchMock = stubApi({
      [bootstrap.recipientsUrl]: () => jsonResponse({
        ...loadedRecipients,
        recipient_preview: {
          ...loadedRecipients.recipient_preview,
          recipient_count: 2,
          left_out: [{ row: null, username: null, address: "not-an-address" }],
        },
      }),
    });

    const wrapper = mount(SendMailForm, { props: { bootstrap, payload: initialPayload } });
    await wrapper.get("#id_manual_to").setValue("ann@example.com, not-an-address, ben@example.com");
    await vi.advanceTimersByTimeAsync(500);

    expect(callsTo(fetchMock, bootstrap.recipientsUrl)).toHaveLength(1);
    expect(wrapper.text()).toContain("2 recipients. 1 address left out: 'not-an-address'.");
    expect(wrapper.find("#send-mail-recipients-inline-warning").exists()).toBe(false);
  });

  it("reports why the server could not load recipients", async () => {
    stubApi({ [bootstrap.recipientsUrl]: () => jsonResponse({ ok: false, error: "Upload a CSV." }, 400) });

    const wrapper = mount(SendMailForm, {
      props: { bootstrap, payload: { ...initialPayload, hasSavedCsvRecipients: true } },
    });
    await wrapper.get("#send-mail-recipients-csv-tab").trigger("click");
    await flushRecipientLoad();

    expect(wrapper.get("#send-mail-recipient-mode").element).toHaveProperty("value", "csv");
    expect(wrapper.get("#send-mail-recipients-csv").classes()).toContain("active");
    expect(wrapper.get("#send-mail-recipients-inline-warning").text()).toBe("Upload a CSV.");
    expect(wrapper.get("#send-mail-recipient-count").text()).toBe("0");
  });

  it("loads a group's members when it is picked", async () => {
    const fetchMock = stubApi({
      [bootstrap.recipientsUrl]: () => jsonResponse({
        ...loadedRecipients,
        recipient_preview: { ...loadedRecipients.recipient_preview, left_out: [{ row: null, username: "bo", address: "" }] },
      }),
    });

    const wrapper = mount(SendMailForm, { props: { bootstrap, payload: initialPayload } });
    await wrapper.get("#send-mail-recipients-group-tab").trigger("click");
    expect(callsTo(fetchMock, bootstrap.recipientsUrl)).toHaveLength(0);
    await wrapper.get("#id_group_cn").setValue("infra");
    await flushRecipientLoad();

    const [body] = callsTo(fetchMock, bootstrap.recipientsUrl);
    expect(body!.get("recipient_mode")).toBe("group");
    expect(body!.get("group_cn")).toBe("infra");
    expect(wrapper.get("#send-mail-recipient-count").text()).toBe("3");
    expect(wrapper.text()).toContain("1 person left out: bo (no email address).");
  });

  it("keeps the subject the operator typed when recipients reload", async () => {
    stubApi({ [bootstrap.recipientsUrl]: () => jsonResponse(loadedRecipients) });

    const wrapper = mount(SendMailForm, { props: { bootstrap, payload: initialPayload }, attachTo: document.body });
    const subject = wrapper.get("#id_subject").element as HTMLInputElement;
    await wrapper.get("#id_subject").setValue("Typed subject");
    await wrapper.get("#send-mail-recipients-group-tab").trigger("click");
    await wrapper.get("#id_group_cn").setValue("infra");
    await flushRecipientLoad();

    expect(wrapper.text()).toContain("{{ full_name }}");
    expect(subject.value).toBe("Typed subject");
  });

  it("sends through the API after confirming in the modal and follows the delivery", async () => {
    const fetchMock = stubApi({ [bootstrap.sendUrl]: () => jsonResponse({ ok: true, sent: 2 }) });

    const wrapper = mount(SendMailForm, { props: { bootstrap, payload: initialPayload }, attachTo: document.body });
    await flushPromises();
    expect(wrapper.text()).toContain("This request has already been approved.");
    expect(wrapper.find("#send-mail-send-confirm-modal").exists()).toBe(false);

    await wrapper.get("#send-mail-send-btn").trigger("click");
    expect(wrapper.get("#send-mail-send-confirm-modal").text()).toContain("Queue 2 emails for delivery");
    const progressPolls = callsTo(fetchMock, bootstrap.mailProgressApiUrl).length;
    await wrapper.get("#send-mail-send-confirm-btn").trigger("click");
    await flushPromises();

    const [body] = callsTo(fetchMock, bootstrap.sendUrl);
    expect(body!.get("recipient_mode")).toBe("manual");
    expect(body!.get("manual_to")).toBe("jim@example.com, bob@example.com");
    expect(body!.get("subject")).toBe("Hello {{ email }}");
    expect(body!.get("action_status")).toBe("approved");
    expect(wrapper.find("#send-mail-send-confirm-modal").exists()).toBe(false);
    expect(wrapper.get(".alert-success").text()).toBe("2 emails queued.");
    expect(wrapper.text()).not.toContain("This request has already been approved.");
    expect(callsTo(fetchMock, bootstrap.mailProgressApiUrl).length).toBeGreaterThan(progressPolls);
  });

  it("says whom a decision's email told, and leads back to the requests", async () => {
    stubApi({
      [bootstrap.sendUrl]: () =>
        jsonResponse({ ok: true, sent: 1, membership_request: { id: 15560, status: "approved", target: "regular19" } }),
    });
    window.history.replaceState(null, "", "/email-tools/send-mail/?type=users&to=regular19&action_status=approved");
    const wrapper = mount(SendMailForm, { props: { bootstrap, payload: initialPayload }, attachTo: document.body });

    await wrapper.get("#send-mail-send-btn").trigger("click");
    await wrapper.get("#send-mail-send-confirm-btn").trigger("click");
    await flushPromises();

    const banner = wrapper.get(".alert-success");
    expect(banner.get("span").text()).toBe("Email sent to regular19. Their request #15560 is approved.");
    expect(banner.get("a").attributes("href")).toBe("/membership/requests/");
    expect(wrapper.text()).not.toContain("1 email queued.");
    // The person pressed Send at the foot of the page.
    expect(document.activeElement).toBe(banner.element);
    // A reload must not say that no email has been sent.
    expect(window.location.search).toBe("?type=users&to=regular19");
    window.history.replaceState(null, "", "/");
  });

  it("warns about a large run in the modal and tells the server it was confirmed", async () => {
    const fetchMock = stubApi({ [bootstrap.sendUrl]: () => jsonResponse({ ok: true, sent: 2 }) });

    const small = mount(SendMailForm, { props: { bootstrap, payload: initialPayload }, attachTo: document.body });
    await small.get("#send-mail-send-btn").trigger("click");
    expect(small.find("#send-mail-large-run-warning").exists()).toBe(false);
    small.unmount();

    const large = mount(SendMailForm, {
      props: { bootstrap, payload: { ...initialPayload, confirmRecipientThreshold: 1 } },
      attachTo: document.body,
    });
    await large.get("#send-mail-send-btn").trigger("click");
    expect(large.get("#send-mail-large-run-warning").text()).toContain("2 recipients");
    await large.get("#send-mail-send-confirm-btn").trigger("click");
    await flushPromises();

    const [body] = callsTo(fetchMock, bootstrap.sendUrl);
    expect(body!.get("confirm_large_run")).toBe("true");
  });

  it("asks before sending without a subject and tells the server it was confirmed", async () => {
    const fetchMock = stubApi({
      [bootstrap.sendUrl]: () => jsonResponse({ ok: true, sent: 2 }),
      [bootstrap.previewUrl]: () => jsonResponse({ subject: "", html: "", text: "" }),
    });
    const wrapper = mount(SendMailForm, { props: { bootstrap, payload: initialPayload }, attachTo: document.body });

    await wrapper.get("#id_subject").setValue("   ");
    await wrapper.get("#send-mail-send-btn").trigger("click");
    const dialog = wrapper.get("#send-mail-send-confirm-modal");
    expect(dialog.text()).toContain("Send without a subject?");
    expect(dialog.get("#send-mail-send-confirm-btn").text()).toBe("Send without a subject");
    await dialog.get("#send-mail-send-confirm-btn").trigger("click");
    await flushPromises();

    await wrapper.get("#id_subject").setValue("News");
    await wrapper.get("#send-mail-send-btn").trigger("click");
    expect(wrapper.get("#send-mail-send-confirm-modal").text()).not.toContain("subject");
    await wrapper.get("#send-mail-send-confirm-btn").trigger("click");
    await flushPromises();

    expect(callsTo(fetchMock, bootstrap.sendUrl).map((body) => body.get("confirm_no_subject"))).toEqual(["true", null]);
  });

  it("does not ask about the subject of a claim invitation, which has its own", async () => {
    const wrapper = mount(SendMailForm, {
      props: {
        bootstrap,
        payload: {
          ...initialPayload,
          form: {
            ...initialPayload.form,
            fields: initialPayload.form.fields.map((field) => (
              { ...field, value: { invitation_action: "org_claim", subject: "" }[field.name] ?? field.value }
            )),
          },
        },
      },
      attachTo: document.body,
    });

    await wrapper.get("#send-mail-send-btn").trigger("click");

    expect(wrapper.get("#send-mail-send-confirm-btn").text()).toBe("Send");
  });

  it("confirms a queued organization claim invitation", async () => {
    stubApi({ [bootstrap.sendUrl]: () => jsonResponse({ ok: true, sent: 1 }) });
    const orgClaimPayload = {
      ...initialPayload,
      form: {
        ...initialPayload.form,
        fields: initialPayload.form.fields.map((field) => (field.name === "invitation_action" ? { ...field, value: "org_claim" } : field)),
      },
    };

    const wrapper = mount(SendMailForm, { props: { bootstrap, payload: orgClaimPayload } });
    await wrapper.get("#send-mail-send-btn").trigger("click");
    await wrapper.get("#send-mail-send-confirm-btn").trigger("click");
    await flushPromises();

    expect(wrapper.get(".alert-success").text()).toBe("1 email queued.");
  });

  it("shows why sending was refused and keeps the form as typed", async () => {
    stubApi({
      [bootstrap.sendUrl]: () => jsonResponse({ ok: false, errors: { reply_to: ["Invalid Reply-To address list: bad"] } }, 400),
    });

    const wrapper = mount(SendMailForm, { props: { bootstrap, payload: initialPayload }, attachTo: document.body });
    const subject = wrapper.get("#id_subject").element as HTMLInputElement;
    await wrapper.get("#id_subject").setValue("Typed subject");
    await wrapper.get("#send-mail-send-btn").trigger("click");
    await wrapper.get("#send-mail-send-confirm-btn").trigger("click");
    await flushPromises();

    expect(wrapper.text()).toContain("Invalid Reply-To address list: bad");
    // The error sits under the control its label points at.
    const replyToLabel = wrapper.findAll("label").find((label) => label.text() === "Reply to:");
    expect(wrapper.get(`#${replyToLabel?.attributes("for")}`).element.tagName).toBe("INPUT");
    expect(wrapper.get(`#${replyToLabel?.attributes("for")}`).element.parentElement?.textContent).toContain("Invalid Reply-To address list: bad");
    expect(wrapper.get("#send-mail-extra-options").classes()).toContain("show");
    expect(wrapper.text()).not.toContain("queued.");
    expect(subject.value).toBe("Typed subject");

    stubApi({ [bootstrap.sendUrl]: () => jsonResponse({ ok: false, error: "No recipients to send to." }, 400) });
    await wrapper.get("#send-mail-send-btn").trigger("click");
    await wrapper.get("#send-mail-send-confirm-btn").trigger("click");
    await flushPromises();
    expect(wrapper.get(".alert-danger").text()).toContain("No recipients to send to.");
  });

  it("goes to the field a send was refused for, or to the alert when none can show it", async () => {
    stubApi({
      [bootstrap.sendUrl]: () => jsonResponse({ ok: false, errors: { reply_to: ["Invalid Reply-To address list: bad"] } }, 400),
    });
    const wrapper = mountForm();
    async function send(): Promise<void> {
      await wrapper.get("#send-mail-send-btn").trigger("click");
      await wrapper.get("#send-mail-send-confirm-btn").trigger("click");
      await flushPromises();
    }

    await send();
    expect(document.activeElement?.id).toBe("id_reply_to");
    expect(wrapper.get('[role="status"].text-danger').text()).toBe("Not sent yet: Reply to: Invalid Reply-To address list: bad");

    const scrolled = vi.fn();
    HTMLElement.prototype.scrollIntoView = scrolled;
    stubApi({ [bootstrap.sendUrl]: () => jsonResponse({ ok: false, error: "Template error: unclosed tag." }, 400) });
    await send();
    expect(scrolled.mock.contexts).toContain(wrapper.get(".alert-danger").element);
    expect(wrapper.get('[role="status"].text-danger').text()).toBe("");
    Reflect.deleteProperty(HTMLElement.prototype, "scrollIntoView");
  });

  it("holds on to a message being written until it is sent", async () => {
    stubApi({ [bootstrap.sendUrl]: () => jsonResponse({ ok: true, sent: 2 }) });
    const wrapper = mountForm();
    await flushPromises();
    const unloadHeld = () => {
      const unload = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(unload);
      return unload.defaultPrevented;
    };
    expect(unloadHeld()).toBe(false);

    await wrapper.get("#id_subject").setValue("Typed subject");
    await flushPromises();
    expect(unloadHeld()).toBe(true);
    await wrapper.get("#id_subject").setValue("Hello {{ email }}");
    await wrapper.get("#id_cc").setValue("cc@example.com");
    await flushPromises();
    expect(unloadHeld()).toBe(true);

    await wrapper.get("#send-mail-send-btn").trigger("click");
    await wrapper.get("#send-mail-send-confirm-btn").trigger("click");
    await flushPromises();
    expect(unloadHeld()).toBe(false);
  });

  it("checks the addresses before asking to send", async () => {
    const wrapper = mount(SendMailForm, { props: { bootstrap, payload: initialPayload } });
    await wrapper.get("#id_cc").setValue("nope");

    expect(wrapper.get("#send-mail-recipients-inline-warning").text()).toBe("Invalid CC address(es): nope");
    await wrapper.get("#send-mail-send-btn").trigger("click");
    expect(wrapper.find("#send-mail-send-confirm-modal").exists()).toBe(false);
  });

  function withFields(values: Record<string, string | string[]>, overrides: Partial<SendMailPayload> = {}): SendMailPayload {
    const fields = initialPayload.form.fields.map((field) => ({ ...field, value: values[field.name] ?? field.value }));
    return { ...initialPayload, ...overrides, form: { ...initialPayload.form, fields } };
  }

  function mountForm(payload: SendMailPayload = initialPayload) {
    return mount(SendMailForm, { props: { bootstrap, payload }, attachTo: document.body });
  }

  it.each([
    // The API sends no mode without a prefill: the group tab is the default.
    ["", "", "Select a group, or switch to CSV recipients."],
    ["csv", "", "Upload a CSV, or switch to Group recipients."],
    ["manual", "", "Add one or more email addresses, or switch to Group/CSV recipients."],
    ["users", "", "Select one or more users, or switch to Group/CSV recipients."],
  ])("does not offer to send in %s mode with %j typed", async (selectedRecipientMode, manualTo, warning) => {
    const wrapper = mountForm(withFields({ manual_to: manualTo }, { selectedRecipientMode }));

    await wrapper.get("#send-mail-send-btn").trigger("click");

    expect(wrapper.get("#send-mail-recipients-inline-warning").text()).toBe(warning);
    expect(wrapper.find("#send-mail-send-confirm-modal").exists()).toBe(false);
  });

  it.each([
    ["cc", "CC"],
    ["bcc", "BCC"],
    ["reply_to", "Reply-To"],
  ])("warns about a bad %s address until that field is fixed", async (name, label) => {
    const wrapper = mountForm();
    const warning = () => wrapper.find("#send-mail-recipients-inline-warning");

    await wrapper.get(`#id_${name}`).setValue("nope");
    expect(warning().text()).toBe(`Invalid ${label} address(es): nope`);
    // Fixing another field leaves the warning.
    await wrapper.get(name === "cc" ? "#id_bcc" : "#id_cc").setValue("ann@example.com");
    expect(warning().text()).toBe(`Invalid ${label} address(es): nope`);
    await wrapper.get(`#id_${name}`).setValue("ann@example.com");
    expect(warning().exists()).toBe(false);
  });

  it("asks for a CSV before loading one, then reuses the loaded file", async () => {
    const fetchMock = stubApi({ [bootstrap.recipientsUrl]: () => jsonResponse(loadedRecipients) });
    const wrapper = mountForm(withFields({}, { selectedRecipientMode: "csv" }));

    await wrapper.get("#send-mail-load-file-btn").trigger("click");
    await flushRecipientLoad();
    expect(wrapper.get("#send-mail-recipients-inline-warning").text()).toBe("Upload a CSV, or switch to Group recipients.");
    expect(callsTo(fetchMock, bootstrap.recipientsUrl)).toHaveLength(0);

    pickFiles(wrapper.get("#id_csv_file").element as HTMLInputElement, [new File(["Email"], "list.csv")]);
    await flushPromises();
    expect(wrapper.find("#send-mail-recipients-inline-warning").exists()).toBe(false);
    await wrapper.get("#send-mail-load-file-btn").trigger("click");
    await flushRecipientLoad();
    expect(wrapper.get("#send-mail-recipient-count").text()).toBe("3");

    // The server now holds the recipients, so the file is no longer needed.
    pickFiles(wrapper.get("#id_csv_file").element as HTMLInputElement, []);
    await wrapper.get("#send-mail-send-btn").trigger("click");
    expect(wrapper.find("#send-mail-send-confirm-modal").exists()).toBe(true);
  });

  it("ignores a recipient answer that a newer request has overtaken", async () => {
    let answerFirst: (response: Response) => void = () => {};
    let requests = 0;
    stubApi({
      [bootstrap.recipientsUrl]: () => {
        requests += 1;
        return requests === 1
          ? new Promise<Response>((resolve) => { answerFirst = resolve; })
          : jsonResponse(loadedRecipients);
      },
    });
    const wrapper = mountForm(withFields({ group_cn: "infra" }, { selectedRecipientMode: "group" }));

    await wrapper.get("#send-mail-recipients-group-tab").trigger("click");
    await flushRecipientLoad();
    await wrapper.get("#id_group_cn").trigger("change");
    await flushRecipientLoad();
    answerFirst(jsonResponse({ ...loadedRecipients, recipient_preview: { ...loadedRecipients.recipient_preview, recipient_count: 900 } }));
    await flushPromises();

    expect(wrapper.get("#send-mail-recipient-count").text()).toBe("3");
  });

  it("puts a refused recipient load on its field", async () => {
    stubApi({ [bootstrap.recipientsUrl]: () => jsonResponse({ ok: false, errors: { manual_to: ["Too many addresses."] } }, 400) });
    const wrapper = mountForm(withFields({ manual_to: "ann@example.com" }));

    await wrapper.get("#send-mail-recipients-manual-tab").trigger("click");
    await flushRecipientLoad();

    expect(wrapper.get("#send-mail-recipients-manual").text()).toContain("Too many addresses.");
    expect(wrapper.find("#send-mail-recipients-inline-warning").exists()).toBe(false);
  });

  function withUsers(picked: string[]): SendMailPayload {
    const payload = withFields({}, { selectedRecipientMode: "users" });
    const field = {
      name: "user_usernames", id: "id_user_usernames", widget: "select-multiple" as const, value: picked, required: false,
      disabled: false, errors: [], attrs: {}, options: [{ value: "bob", label: "Bob" }],
    };
    return { ...payload, form: { ...payload.form, fields: [...payload.form.fields, field] } };
  }

  it("drops a pending recipient load when the addresses or users are cleared", async () => {
    vi.useFakeTimers();
    const fetchMock = stubApi({});
    const wrapper = mountForm(withUsers(["bob"]));
    const spinner = () => wrapper.find("#send-mail-recipient-count .spinner-border");

    await wrapper.get("#send-mail-recipients-users-tab").trigger("click");
    expect(spinner().exists()).toBe(true);
    await wrapper.get("#id_user_usernames").setValue([]);
    expect(spinner().exists()).toBe(false);

    await wrapper.get("#send-mail-recipients-manual-tab").trigger("click");
    await wrapper.get("#id_manual_to").setValue("ann@example.com");
    expect(spinner().exists()).toBe(true);
    await wrapper.get("#id_manual_to").setValue("");
    expect(spinner().exists()).toBe(false);
    await vi.advanceTimersByTimeAsync(1000);

    expect(callsTo(fetchMock, bootstrap.recipientsUrl)).toHaveLength(0);
  });

  it("loads the recipients of users picked through select2", async () => {
    vi.useFakeTimers();
    const fetchMock = stubApi({ [bootstrap.recipientsUrl]: () => jsonResponse(loadedRecipients) });
    let pick: () => void = () => {};
    const jquery = Object.assign(
      () => ({ select2: () => {}, on: (_event: string, handler: () => void) => { pick = handler; } }),
      { fn: { select2: () => {} } },
    );
    vi.stubGlobal("jQuery", jquery);
    const wrapper = mountForm(withUsers([]));

    // select2 changes the <option>s without a native change event.
    (wrapper.get("#id_user_usernames").element as HTMLSelectElement).options[0]!.selected = true;
    pick();
    await vi.advanceTimersByTimeAsync(200);

    const [body] = callsTo(fetchMock, bootstrap.recipientsUrl);
    expect(body!.getAll("user_usernames")).toEqual(["bob"]);
    expect(wrapper.get("#send-mail-recipient-count").text()).toBe("3");
  });

  it("lists the form-wide reasons a send was refused, and sends nothing when the dialog is cancelled", async () => {
    const fetchMock = stubApi({
      [bootstrap.sendUrl]: () => jsonResponse({ ok: false, errors: { __all__: ["Outbound mail is disabled."] } }, 400),
    });
    const wrapper = mountForm();

    await wrapper.get("#send-mail-send-btn").trigger("click");
    await wrapper.get("#send-mail-send-confirm-modal .btn-outline-secondary").trigger("click");
    expect(wrapper.find("#send-mail-send-confirm-modal").exists()).toBe(false);
    expect(callsTo(fetchMock, bootstrap.sendUrl)).toHaveLength(0);

    await wrapper.get("#send-mail-send-btn").trigger("click");
    await wrapper.get("#send-mail-send-confirm-btn").trigger("click");
    await flushPromises();
    expect(wrapper.get(".alert-danger").text()).toBe("Outbound mail is disabled.");
    expect(wrapper.text()).not.toContain("queued.");
  });

  it("closes the delivery dialog when the server no longer knows the run", async () => {
    vi.useFakeTimers();
    let polls = 0;
    stubApi({
      [bootstrap.mailProgressApiUrl]: () => {
        polls += 1;
        return jsonResponse({
          ok: true,
          mail_progress: polls === 1 ? { state: "running", total: 5, processed: 1, emailed: 1, skipped: 0, failures: 0 } : null,
        });
      },
    });
    const wrapper = mountForm();
    await flushPromises();
    expect(wrapper.find("[data-mail-progress-counts]").exists()).toBe(true);

    await vi.advanceTimersByTimeAsync(1000);

    expect(wrapper.find("[data-mail-progress-counts]").exists()).toBe(false);
  });

  it("opens and closes the additional options", async () => {
    const wrapper = mountForm();
    const toggle = wrapper.get("#send-mail-extra-options-toggle");

    await toggle.trigger("click");

    expect(wrapper.get("#send-mail-extra-options").classes()).toContain("show");
    expect(toggle.attributes("aria-expanded")).toBe("true");
  });

  it("keeps Send disabled, saying why, until there are recipients", () => {
    const withoutRecipients = mount(SendMailForm, {
      props: {
        bootstrap,
        payload: { ...initialPayload, recipientPreview: { ...initialPayload.recipientPreview, recipientCount: 0 } },
      },
    });
    const blocked = withoutRecipients.get("#send-mail-send-btn");
    expect(blocked.attributes("disabled")).toBeDefined();
    expect(blocked.element.parentElement?.getAttribute("title")).toBe("Add recipients first.");

    const send = mount(SendMailForm, { props: { bootstrap, payload: initialPayload } }).get("#send-mail-send-btn");
    expect(send.attributes("disabled")).toBeUndefined();
    expect(send.element.parentElement?.getAttribute("title")).toBe("Send emails now");
  });

  it("renders the compose controls and selects the payload's template", async () => {
    const wrapper = mount(SendMailForm, {
      props: {
        bootstrap,
        payload: {
          ...initialPayload,
          templates: [
            { id: 31, name: "Original Send Mail Template" },
            { id: 32, name: "New Send Mail Template" },
          ],
          recipientPreview: {
            variables: [{ name: "full_name", example: "Alice User" }],
            recipientCount: 1,
            firstContext: { full_name: "Alice User" },
            leftOut: [],
            duplicates: [],
            recipients: [],
          },
          compose: {
            selectedTemplateId: 32,
            preview: {
              subject: "Hello Alice User",
              html: "<p>Hello Alice User</p>",
              text: "Hello Alice User",
            },
            check: null,
          },
        },
      },
      attachTo: document.body,
    });

    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(wrapper.text()).toContain("Available variables");
    expect(wrapper.find('[data-compose-action="copy-html-to-text"]').exists()).toBe(true);
    const selectedTemplate = wrapper.get('select[name="email_template_id"] option:checked');
    expect(selectedTemplate.element).toHaveProperty("value", "32");
    expect(selectedTemplate.text()).toBe("New Send Mail Template");
  });

  it("adopts a delivery already running for this operator and reports its progress", async () => {
    const running = {
      state: "running" as const,
      total: 1200, processed: 300, emailed: 298, skipped: 2, failures: 0, message: "",
    };
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ok: true, mail_progress: running }), { status: 200 })));

    const wrapper = mount(SendMailForm, { props: { bootstrap, payload: initialPayload } });
    await flushPromises();

    expect(wrapper.get(".modal-title").text()).toBe("Sending emails...");
    expect(wrapper.get("[data-mail-progress-counts]").text()).toContain("300 of 1200 emails queued");
    expect(wrapper.get("[data-mail-progress-counts]").text()).toContain("2 skipped");
  });

  it("acknowledges a finished run so it stops being reported", async () => {
    const done = {
      state: "done" as const,
      total: 1200, processed: 1200, emailed: 1200, skipped: 0, failures: 0, message: "",
    };
    const fetchMock = vi.fn(async (_url: string) => new Response(JSON.stringify({ ok: true, mail_progress: done }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(SendMailForm, { props: { bootstrap, payload: initialPayload } });
    await flushPromises();

    expect(wrapper.get(".modal-title").text()).toBe("Emails queued");
    await wrapper.get("[data-mail-progress-continue]").trigger("click");
    await flushPromises();

    expect(wrapper.find("[data-mail-progress-counts]").exists()).toBe(false);
    expect(fetchMock.mock.calls.some((call) => String(call[0]).includes("mail-progress/ack"))).toBe(true);
  });

  it("keeps attached files as references and lets the operator remove them", async () => {
    const wrapper = mount(SendMailForm, {
      props: {
        bootstrap,
        payload: {
          ...initialPayload,
          attachments: [
            { token: "tok-invoice", name: "AlmaLinux_OS_Foundation_Invoice_0042-2026-482915.pdf", size: 45122 },
            { token: "tok-agenda", name: "agenda.pdf", size: 2048 },
            { token: "tok-note", name: "note.txt", size: 900 },
            { token: "tok-video", name: "video.mp4", size: 3 * 1024 * 1024 },
          ],
        },
      },
    });
    await flushPromises();

    const options = wrapper.get("#send-mail-extra-options");
    // Attachments must be visible without the operator having to open the section.
    expect(options.classes()).toContain("show");
    const references = () => options.findAll('input[type="hidden"][name="attachment"]').map((input) => (input.element as HTMLInputElement).value);
    expect(references()).toEqual(["tok-invoice", "tok-agenda", "tok-note", "tok-video"]);
    expect(options.text()).toContain("AlmaLinux_OS_Foundation_Invoice_0042-2026-482915.pdf");
    expect(options.text()).toContain("44.1 KB");
    expect(options.text()).toContain("900 B");
    expect(options.text()).toContain("3 MB");

    await options.get('button[aria-label="Remove agenda.pdf"]').trigger("click");

    expect(references()).toEqual(["tok-invoice", "tok-note", "tok-video"]);
    expect(options.text()).not.toContain("agenda.pdf");
  });

  function pickFiles(input: HTMLInputElement, files: File[]): void {
    Object.defineProperty(input, "files", { value: files, configurable: true });
    input.dispatchEvent(new Event("change"));
  }

  it("uploads picked files right away and keeps the picker free for more", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({
      ok: true,
      attachments: [{ token: "tok-notes", name: "notes.txt", size: 5 }],
    })));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(SendMailForm, {
      props: { bootstrap, payload: { ...initialPayload, attachments: [{ token: "tok-agenda", name: "agenda.pdf", size: 2048 }] } },
    });
    await flushPromises();

    const input = wrapper.get("#send-mail-attachments").element as HTMLInputElement;
    pickFiles(input, [new File(["notes"], "notes.txt", { type: "text/plain" })]);
    await flushPromises();

    // The page also polls delivery progress on load; only the upload matters here.
    const uploadCalls = (fetchMock.mock.calls as unknown as Array<[string, RequestInit]>).filter(
      ([url]) => url === "/api/v1/email-tools/send-mail/attachments",
    );
    expect(uploadCalls).toHaveLength(1);
    const [, init] = uploadCalls[0]!;
    expect((init.headers as Record<string, string>)["X-CSRFToken"]).toBe("csrf-token");
    const body = init.body as FormData;
    expect((body.getAll("files") as File[]).map((file) => file.name)).toEqual(["notes.txt"]);
    // The server checks size and name clashes against what is already attached.
    expect(body.getAll("attachment")).toEqual(["tok-agenda"]);

    const references = wrapper.findAll('input[type="hidden"][name="attachment"]').map((node) => (node.element as HTMLInputElement).value);
    expect(references).toEqual(["tok-agenda", "tok-notes"]);
    expect(input.value).toBe("");
    // Files are uploaded on selection, never again with the form.
    expect(input.getAttribute("name")).toBeNull();
    vi.unstubAllGlobals();
  });

  it("uploads nothing when the file picker is closed without a choice", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ ok: true, mail_progress: null })));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(SendMailForm, { props: { bootstrap, payload: initialPayload } });
    await flushPromises();

    pickFiles(wrapper.get("#send-mail-attachments").element as HTMLInputElement, []);
    await flushPromises();

    const urls = (fetchMock.mock.calls as unknown as Array<[string]>).map(([url]) => url);
    expect(urls).not.toContain("/api/v1/email-tools/send-mail/attachments");
    vi.unstubAllGlobals();
  });

  it("reports a rejected upload without losing the files already attached", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(
      JSON.stringify({ ok: false, error: "Attachments are too large: the total limit is 20 MB." }),
      { status: 400 },
    )));
    const wrapper = mount(SendMailForm, {
      props: { bootstrap, payload: { ...initialPayload, attachments: [{ token: "tok-agenda", name: "agenda.pdf", size: 2048 }] } },
    });
    await flushPromises();

    pickFiles(wrapper.get("#send-mail-attachments").element as HTMLInputElement, [new File(["x"], "huge.bin")]);
    await flushPromises();

    expect(wrapper.get("#send-mail-extra-options").text()).toContain("Attachments are too large: the total limit is 20 MB.");
    expect(wrapper.findAll('input[type="hidden"][name="attachment"]')).toHaveLength(1);
    vi.unstubAllGlobals();
  });

  it("offers no Save for a message to one request's person, only Save as", () => {
    const wrapper = mount(SendMailForm, {
      props: { bootstrap, payload: payloadWith({ fields: { extra_context_json: '{"membership_request_id": "7"}' } }) },
    });

    expect(wrapper.find('[data-compose-action="save"]').exists()).toBe(false);
    expect(wrapper.find('[data-compose-action="save-as"]').exists()).toBe(true);
  });

  it("names an unknown variable beside Send, fixes it on request and counts empty values", async () => {
    stubApi({ [bootstrap.previewUrl]: () => jsonResponse({ subject: "", html: "", text: "", check: noCheck }) });
    const wrapper = mount(SendMailForm, {
      props: {
        bootstrap,
        payload: payloadWith({
          fields: { subject: "{{ fulname|upper }} fulname", text_content: "{% if fulname %}{{ fulname }}{% endif %}" },
          check: {
            ...noCheck,
            unknown_variables: [{ name: "fulname", suggestion: "full_name" }],
            empty_variables: [{ name: "phone", count: 1 }],
          },
        }),
      },
      attachTo: document.body,
    });

    expect(wrapper.text()).toContain("{{ fulname }} isn't a variable here. It will be left empty in all 2 emails.");
    expect(wrapper.text()).toContain("phone is empty for 1 person.");
    expect(wrapper.get("#send-mail-send-btn").text()).toBe("Send 2 emails anyway");

    await wrapper.findAll("button").find((button) => button.text() === "Fix it")!.trigger("click");

    // Only inside tags: the same word in the text around them stays.
    expect(wrapper.get<HTMLInputElement>("#id_subject").element.value).toBe("{{ full_name|upper }} fulname");
    expect(wrapper.get<HTMLInputElement>("input[name='text_content']").element.value)
      .toBe("{% if full_name %}{{ full_name }}{% endif %}");
  });

  it("does not send a message with a template mistake, and says where it is", async () => {
    vi.useFakeTimers();
    stubApi({
      [bootstrap.previewUrl]: () => jsonResponse({
        ok: false,
        error: "Template error: Unclosed tag",
        check: {
          ...noCheck,
          errors: [{ part: "html", line: 1, message: "Unclosed tag", tag: "if x", end_tag: "endif" }],
        },
      }, 400),
    });
    const wrapper = mount(SendMailForm, { props: { bootstrap, payload: payloadWith({}) }, attachTo: document.body });

    await wrapper.get("#id_subject").setValue("Broken");
    await vi.advanceTimersByTimeAsync(100);

    expect(wrapper.text()).toContain("The HTML version has a mistake on line 1: {% if x %} is never closed with {% endif %}.");
    expect(wrapper.text()).toContain("Go to line 1");
    expect(wrapper.get("#send-mail-send-btn").attributes("disabled")).toBeDefined();
  });

  it("speaks of several addresses listed twice in the plural", () => {
    const duplicates = [{ address: "a@example.com", rows: [2, 4], count: 2 }, { address: "b@example.com", rows: [], count: 3 }];
    const wrapper = mount(SendMailForm, { props: { bootstrap, payload: payloadWith({ recipientPreview: { duplicates } }) } });

    expect(wrapper.text()).toContain(
      "Listed twice or more, and get an email for each: a@example.com (rows 2, 4), b@example.com (3 times).",
    );
  });

  it("names the rows and addresses left out or listed twice, and shows who is left", async () => {
    const recipients = Array.from({ length: 30 }, (_, index) => ({ email: `p${index}@example.com`, name: `Person ${index}`, username: "" }));
    const wrapper = mount(SendMailForm, {
      props: {
        bootstrap,
        payload: payloadWith({
          recipientPreview: {
            recipientCount: 30,
            leftOut: [{ row: 3, username: null, address: "not-an-address" }],
            duplicates: [{ address: "p1@example.com", rows: [2, 4], count: 2 }],
            recipients,
          },
        }),
      },
    });

    expect(wrapper.text()).toContain("30 recipients. 1 row left out: 'not-an-address' (row 3).");
    expect(wrapper.text()).toContain("Listed twice or more, and gets an email for each: p1@example.com (rows 2, 4).");
    expect(wrapper.text()).not.toContain("p0@example.com");

    await wrapper.findAll("button").find((button) => button.text() === "Show recipients")!.trigger("click");
    expect(wrapper.text()).toContain("p0@example.com");
    expect(wrapper.text()).not.toContain("p29@example.com");

    await wrapper.get('a[aria-label="Next"]').trigger("click");
    expect(wrapper.text()).toContain("p29@example.com");

    // A search starts again from its first page.
    await wrapper.get('input[aria-label="Search recipients"]').setValue("person 7");
    expect(wrapper.text()).toContain("p7@example.com");
    expect(wrapper.text()).not.toContain("p29@example.com");
  });
});
