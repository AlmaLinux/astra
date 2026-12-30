import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import { expectBroughtIntoView, watchScroll } from "../../shared/__tests__/confirmationSupport";
import EmailTemplateEditorPage from "../EmailTemplateEditorPage.vue";
import type { EmailTemplateEditorBootstrap } from "../types";

const bootstrap: EmailTemplateEditorBootstrap = {
  apiUrl: "/api/v1/email-tools/templates/7/editor",
  listUrl: "/email-tools/templates/",
  editUrlTemplate: "/email-tools/templates/__template_id__/",
  submitUrl: "/api/v1/email-tools/templates/7/edit",
  createUrl: "/api/v1/email-tools/templates/create",
  previewUrl: "/api/v1/email-tools/templates/render-preview",
  deleteUrl: "/api/v1/email-tools/templates/7/delete",
};

const fields = [
  {
    name: "name",
    id: "id_name",
    widget: "text",
    value: "membership-request-rfi",
    required: true,
    disabled: true,
    errors: ["This template is referenced by the app configuration and cannot be renamed. Update settings (or switch to a different template) first."],
    attrs: { class: "form-control", required: "required" },
  },
  {
    name: "description",
    id: "id_description",
    widget: "text",
    value: "Locked",
    required: false,
    disabled: false,
    errors: [],
    attrs: { class: "form-control" },
  },
  {
    name: "subject",
    id: "id_subject",
    widget: "text",
    value: "Hello {{ username }}",
    required: false,
    disabled: false,
    errors: [],
    attrs: { class: "form-control" },
  },
  {
    name: "html_content",
    id: "id_html_content",
    widget: "textarea",
    value: "<p>Hello {{ username }}</p>",
    required: false,
    disabled: false,
    errors: [],
    attrs: { class: "form-control", rows: "12", spellcheck: "true" },
  },
  {
    name: "text_content",
    id: "id_text_content",
    widget: "textarea",
    value: "Hello {{ username }}",
    required: false,
    disabled: false,
    errors: [],
    attrs: { class: "form-control", rows: "12", spellcheck: "true" },
  },
];

// The editor API's response for a locked template whose last save was refused.
const lockedPayload = {
  mode: "edit",
  template: { id: 7, name: "membership-request-rfi", description: "Locked", is_locked: true },
  can_edit_system_templates: true,
  system_template_names: ["membership-request-rfi"],
  form: { is_bound: true, non_field_errors: ["Cannot save right now."], fields },
  compose: {
    selected_template_id: 7,
    template_options: [{ id: 7, name: "membership-request-rfi" }],
    available_variables: [{ name: "username", example: "-username-" }],
    preview: { subject: "Hello -username-", html: "<p>Hello -username-</p>", text: "Hello -username-" },
  },
};

const unlockedPayload = {
  ...lockedPayload,
  template: { id: 7, name: "custom-template", description: "Custom", is_locked: false },
  form: {
    is_bound: false,
    non_field_errors: [],
    fields: fields.map((field) => (
      field.name === "name" ? { ...field, value: "custom-template", disabled: false, errors: [] } : { ...field, errors: [] }
    )),
  },
};

// Serves the editor payload from `bootstrap.apiUrl` and answers every other request with `onPost`.
function stubApi(payload: object, onPost: () => Response = () => new Response("{}", { status: 500 })): ReturnType<typeof vi.fn> {
  const fetchMock = vi.fn(async (url: string) => (url === bootstrap.apiUrl ? new Response(JSON.stringify(payload)) : onPost()));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function posts(fetchMock: ReturnType<typeof vi.fn>): Array<{ url: string; body: FormData; init: RequestInit }> {
  return (fetchMock.mock.calls as Array<[string, RequestInit]>)
    .filter(([url]) => url !== bootstrap.apiUrl)
    .map(([url, init]) => ({ url, body: init.body as FormData, init }));
}

describe("EmailTemplateEditorPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("loads the editor from the API into the compose card", async () => {
    stubApi(lockedPayload);

    const wrapper = mount(EmailTemplateEditorPage, { props: { bootstrap } });
    expect(wrapper.text()).toBe("Loading email template...");
    await flushPromises();

    expect(wrapper.find("form").attributes("action")).toBeUndefined();
    expect(wrapper.text()).toContain("Template details");
    expect(wrapper.text()).toContain("This template is referenced by the app configuration and cannot be renamed.");
    expect(wrapper.get("#id_name").attributes("disabled")).toBeDefined();
    expect(wrapper.get("label[for='id_name']").text()).toBe("Name: *Required");
    expect(wrapper.get("label[for='id_description']").text()).toBe("Description:");
    const lockedDelete = wrapper.findAll("button").find((button) => button.text() === "Delete")!;
    expect(lockedDelete.attributes("disabled")).toBeDefined();
    expect(lockedDelete.element.parentElement?.getAttribute("title")).toBe("This template is referenced by the app configuration and cannot be deleted.");
    expect(wrapper.get<HTMLInputElement>("#id_subject").element.value).toBe("Hello {{ username }}");
    expect(wrapper.get<HTMLInputElement>("input[name='html_content']").element.value).toBe("<p>Hello {{ username }}</p>");
    expect(wrapper.get("iframe[title='Rendered HTML preview']").attributes("srcdoc")).toContain("<p>Hello -username-</p>");
    expect(wrapper.text()).toContain("Cannot save right now.");
    // The editor starts from the saved template.
    expect(wrapper.get("[data-compose-unsaved-badge]").classes()).toContain("d-none");
  });

  it("says so when the template cannot be loaded", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ok: false, error: "Not found." }), { status: 404 })));

    const wrapper = mount(EmailTemplateEditorPage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("Unable to load the email template right now.");
    expect(wrapper.find("form").exists()).toBe(false);
  });

  it("saves the template through the API and reports it on the page", async () => {
    const fetchMock = stubApi(unlockedPayload, () => new Response(JSON.stringify({ ok: true, id: 7 })));

    const scroll = watchScroll();
    const wrapper = mount(EmailTemplateEditorPage, { props: { bootstrap }, attachTo: document.body });
    await flushPromises();
    await wrapper.get("#id_description").setValue("Updated description");
    await wrapper.get("form").trigger("submit");
    await flushPromises();
    const first = wrapper.get(".alert-success").element;
    expectBroughtIntoView(first, scroll);
    // Saving again says so again.
    await wrapper.get("form").trigger("submit");
    await flushPromises();
    const second = wrapper.get(".alert-success").element;
    expectBroughtIntoView(second, scroll);
    expect(second).not.toBe(first);

    const [{ url, body, init }] = posts(fetchMock) as [{ url: string; body: FormData; init: RequestInit }];
    expect(url).toBe("/api/v1/email-tools/templates/7/edit");
    expect((init.headers as Record<string, string>)["X-CSRFToken"]).toBe("csrf-token");
    expect(body.get("name")).toBe("custom-template");
    expect(body.get("description")).toBe("Updated description");
    expect(body.get("subject")).toBe("Hello {{ username }}");
    expect(body.get("html_content")).toBe("<p>Hello {{ username }}</p>");
    expect(wrapper.get(".alert-success").text()).toBe("Saved template: custom-template.");
  });

  it("shows a protected template read-only, offering only a new name, unless the user may change it", async () => {
    const withoutPermission = { ...lockedPayload, can_edit_system_templates: false };

    stubApi(withoutPermission);
    const blocked = mount(EmailTemplateEditorPage, { props: { bootstrap }, attachTo: document.body });
    await flushPromises();
    expect(blocked.get("[data-system-template-blocked]").text()).toBe(
      "You can't change this template. It is one Astra sends itself. You can save it under another name.",
    );
    for (const id of ["#id_description", "#id_subject"]) {
      expect(blocked.get(id).attributes("disabled")).toBeDefined();
    }
    expect(blocked.find('button[type="submit"]').exists()).toBe(false);

    await blocked.findAll("button").find((button) => button.text() === "Save as…")!.trigger("click");
    await flushPromises();
    expect(document.body.textContent).toContain("Create a new template from the current subject and contents?");
    blocked.unmount();
    document.body.innerHTML = "";

    stubApi(lockedPayload);
    const allowed = mount(EmailTemplateEditorPage, { props: { bootstrap } });
    await flushPromises();
    expect(allowed.get('button[type="submit"]').attributes("disabled")).toBeUndefined();
    expect(allowed.find("[data-system-template-blocked]").exists()).toBe(false);
  });

  it("disables Save when a Send Mail holder types a system template name", async () => {
    stubApi({ ...unlockedPayload, can_edit_system_templates: false });
    const wrapper = mount(EmailTemplateEditorPage, { props: { bootstrap } });
    await flushPromises();
    expect(wrapper.get('button[type="submit"]').attributes("disabled")).toBeUndefined();

    await wrapper.get("#id_name").setValue("membership-request-rfi");

    expect(wrapper.get('button[type="submit"]').attributes("disabled")).toBeDefined();
  });

  it("shows the API's field and form errors without leaving the editor", async () => {
    stubApi(unlockedPayload, () => new Response(JSON.stringify({
      ok: false,
      errors: { name: ["A template with this name already exists."], __all__: ["Template error: bad tag"] },
    }), { status: 400 }));

    const wrapper = mount(EmailTemplateEditorPage, { props: { bootstrap } });
    await flushPromises();
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(wrapper.text()).toContain("A template with this name already exists.");
    expect(wrapper.get(".alert-danger").text()).toContain("Template error: bad tag");
    expect(wrapper.find(".alert-success").exists()).toBe(false);
  });

  it("shows why the save was refused outright", async () => {
    stubApi(unlockedPayload, () => new Response(JSON.stringify({ ok: false, error: "Permission denied." }), { status: 403 }));

    const wrapper = mount(EmailTemplateEditorPage, { props: { bootstrap } });
    await flushPromises();
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("Permission denied.");
    expect(wrapper.find(".alert-success").exists()).toBe(false);
    expect(wrapper.get('button[type="submit"]').attributes("disabled")).toBeUndefined();
  });

  it("keeps the template when the delete dialog is cancelled", async () => {
    const fetchMock = stubApi(unlockedPayload);
    const wrapper = mount(EmailTemplateEditorPage, { props: { bootstrap } });
    await flushPromises();

    await wrapper.get('button[title="Delete this template"]').trigger("click");
    await wrapper.get("#email-template-delete-modal .modal-footer button:not(.btn-danger)").trigger("click");

    expect(wrapper.find("#email-template-delete-modal").exists()).toBe(false);
    expect(posts(fetchMock)).toHaveLength(0);
  });

  it("opens the new template's edit page after creating it", async () => {
    const fetchMock = stubApi({ ...unlockedPayload, mode: "create", template: null }, () => new Response(JSON.stringify({ ok: true, id: 42 })));
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });

    const wrapper = mount(EmailTemplateEditorPage, {
      props: { bootstrap: { ...bootstrap, submitUrl: "/api/v1/email-tools/templates/create", deleteUrl: null } },
    });
    await flushPromises();
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(assign).toHaveBeenCalledWith("/email-tools/templates/42/");
    // The next page is the one to say it was created.
    expect(posts(fetchMock)[0]!.body.get("announce")).toBe("1");
  });

  it("deletes the template from a Vue-controlled modal and returns to the list", async () => {
    const fetchMock = stubApi(unlockedPayload, () => new Response(JSON.stringify({ ok: true })));
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });

    const wrapper = mount(EmailTemplateEditorPage, { props: { bootstrap } });
    await flushPromises();
    expect(wrapper.find("#email-template-delete-modal").exists()).toBe(false);

    await wrapper.get('button[title="Delete this template"]').trigger("click");
    const modal = wrapper.get("#email-template-delete-modal");
    expect(modal.text()).toContain("custom-template");
    await modal.get("button.btn-danger").trigger("click");
    await flushPromises();

    expect(posts(fetchMock)[0]!.url).toBe("/api/v1/email-tools/templates/7/delete");
    expect(posts(fetchMock)[0]!.body.get("announce")).toBe("1");
    expect(assign).toHaveBeenCalledWith("/email-tools/templates/");
  });

  it("previews an edit, but does not refresh the preview on mount since the payload already has one", async () => {
    vi.useFakeTimers();
    const fetchMock = stubApi(unlockedPayload, () => new Response(JSON.stringify({ subject: "", html: "<p>Refreshed</p>", text: "Refreshed" })));

    const wrapper = mount(EmailTemplateEditorPage, { props: { bootstrap } });
    await vi.runAllTimersAsync();
    expect(posts(fetchMock)).toHaveLength(0);

    await wrapper.get("#id_subject").setValue("Edited subject");
    await vi.advanceTimersByTimeAsync(50);

    const { url, body } = posts(fetchMock)[0]!;
    expect(url).toBe(bootstrap.previewUrl);
    expect(body.get("subject")).toBe("Edited subject");
    expect(wrapper.get("iframe[title='Rendered HTML preview']").attributes("srcdoc")).toContain("<p>Refreshed</p>");
    expect(wrapper.get("[data-compose-unsaved-badge]").classes()).not.toContain("d-none");
  });

  it("has one unsaved state for the mark and the question, which a failed save keeps", async () => {
    let status = 400;
    stubApi(unlockedPayload, () => new Response(JSON.stringify(status === 200 ? { ok: true, id: 7 } : { ok: false, error: "No." }), { status }));
    const wrapper = mount(EmailTemplateEditorPage, { props: { bootstrap }, attachTo: document.body });
    await flushPromises();
    const badge = () => !wrapper.get("[data-compose-unsaved-badge]").classes().includes("d-none");
    const unloadHeld = () => {
      const unload = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(unload);
      return unload.defaultPrevented;
    };

    await wrapper.get("#id_description").setValue("Another");
    await flushPromises();
    expect([badge(), unloadHeld()]).toEqual([true, true]);

    await wrapper.get("form").trigger("submit");
    await flushPromises();
    expect([badge(), unloadHeld()]).toEqual([true, true]);

    status = 200;
    await wrapper.get("form").trigger("submit");
    await flushPromises();
    expect([badge(), unloadHeld()]).toEqual([false, false]);
  });

  it("goes to a name that is taken and says so beside Save", async () => {
    stubApi(unlockedPayload, () => new Response(
      JSON.stringify({ ok: false, errors: { name: ["A template with this name already exists."] } }),
      { status: 400 },
    ));
    const wrapper = mount(EmailTemplateEditorPage, { props: { bootstrap }, attachTo: document.body });
    await flushPromises();

    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(document.activeElement?.id).toBe("id_name");
    expect(wrapper.get('[role="status"].text-danger').text()).toBe("Not saved yet: Name: A template with this name already exists.");
    wrapper.unmount();
  });

  it("treats the saved content as the new baseline", async () => {
    stubApi(unlockedPayload, () => new Response(JSON.stringify({ ok: true, id: 7 })));
    const wrapper = mount(EmailTemplateEditorPage, { props: { bootstrap } });
    await flushPromises();

    await wrapper.get("#id_subject").setValue("Edited subject");
    expect(wrapper.get("[data-compose-unsaved-badge]").classes()).not.toContain("d-none");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(wrapper.get("[data-compose-unsaved-badge]").classes()).toContain("d-none");
  });
});
