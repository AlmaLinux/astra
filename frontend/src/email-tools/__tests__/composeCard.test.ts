import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";
import { defineComponent, h } from "vue";

import ComposeCard from "../ComposeCard.vue";
import type { ComposeFieldSpec } from "../types";
import { useComposeCard, type UseComposeCardOptions } from "../useComposeCard";

function field(name: string): ComposeFieldSpec {
  return { id: `id_${name}`, name, cssClass: "form-control", attrs: {}, errors: [] };
}

// CodeMirror needs real layout; the editor has its own test.
const CodeEditorStub = defineComponent({
  props: { modelValue: { type: String, required: true }, id: { type: String, default: "" }, name: { type: String, required: true } },
  emits: ["update:modelValue"],
  setup(props, { emit }) {
    return () => h("textarea", {
      id: props.id,
      name: props.name,
      value: props.modelValue,
      onInput: (event: Event) => emit("update:modelValue", (event.target as HTMLTextAreaElement).value),
    });
  },
});

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), { status });
}

const mounted: VueWrapper[] = [];

function mountCard(options: Partial<UseComposeCardOptions> = {}, props: Record<string, unknown> = {}) {
  let compose!: ReturnType<typeof useComposeCard>;
  const host = mount(defineComponent({
    setup() {
      compose = useComposeCard({
        previewUrl: () => "/preview/",
        saveUrlTemplate: "/api/v1/templates/__template_id__/edit",
        saveAsUrl: "/api/v1/templates/create",
        initial: { values: { subject: "Subject", html: "<p>HTML</p>", text: "Text" }, templateOptions: [{ id: 7, name: "Election template" }] },
        ...options,
      });
      // The pages render the card inside their own form.
      return () => h("form", [h(ComposeCard, {
        compose,
        availableVariables: [{ name: "name", example: "Ada" }],
        subjectField: field("subject"),
        htmlContentField: field("html_content"),
        textContentField: field("text_content"),
        ...props,
      })]);
    },
  }), { attachTo: document.body, global: { stubs: { CodeEditorField: CodeEditorStub } } });
  mounted.push(host);
  return { compose, host };
}

function iframe(title: string): HTMLIFrameElement {
  return document.querySelector<HTMLIFrameElement>(`iframe[title='${title}']`)!;
}

describe("ComposeCard", () => {
  afterEach(() => {
    mounted.splice(0).forEach((wrapper) => wrapper.unmount());
    document.body.innerHTML = "";
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("shows markup in the text preview literally and keeps both previews in script-less iframes", async () => {
    const { compose } = mountCard({ initial: { preview: { subject: "", html: "<p>HTML</p>", text: "<b>x</b> & more" } } });
    await flushPromises();

    const textDoc = iframe("Rendered text preview").srcdoc;
    expect(textDoc).toContain("&lt;b&gt;x&lt;/b&gt; &amp; more");
    expect(textDoc).not.toContain("<b>x</b>");

    compose.preview.value = { subject: "", html: "<p>New</p>", text: "<i>y</i>" };
    await flushPromises();
    expect(iframe("Rendered text preview").srcdoc).toContain("&lt;i&gt;y&lt;/i&gt;");
    expect(iframe("Rendered HTML preview").srcdoc).toContain("<p>New</p>");
    for (const frame of document.querySelectorAll("iframe")) {
      expect(frame.getAttribute("sandbox")).toBe("allow-popups");
    }
  });

  // Wrapping it would nest <html> and <body>.
  it("previews a complete HTML document as it is", async () => {
    const html = "<!doctype html><html><body><p>Whole</p></body></html>";
    mountCard({ initial: { preview: { subject: "", html, text: "" } } });
    await flushPromises();

    expect(iframe("Rendered HTML preview").srcdoc).toBe(html);
  });

  it("sends what is typed in the editors, and copies the HTML into the text on request", async () => {
    const { compose } = mountCard();
    await flushPromises();
    const html = document.querySelector<HTMLTextAreaElement>("#id_html_content")!;
    const text = document.querySelector<HTMLTextAreaElement>("#id_text_content")!;

    html.value = "<p>Typed <strong>HTML</strong></p>";
    html.dispatchEvent(new Event("input"));
    text.value = "Typed text";
    text.dispatchEvent(new Event("input"));
    expect(compose.values()).toMatchObject({ html: "<p>Typed <strong>HTML</strong></p>", text: "Typed text" });

    document.querySelector<HTMLButtonElement>('[data-compose-action="copy-html-to-text"]')!.click();
    await flushPromises();
    expect(text.value).toBe("Typed **HTML**");
  });

  it("keeps the content, with nothing to save over, when (None) is chosen", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { compose } = mountCard({ initial: { values: { subject: "Mine", html: "", text: "" }, selectedTemplateId: 7, templateOptions: [{ id: 7, name: "T" }] } });
    await flushPromises();

    const select = document.querySelector<HTMLSelectElement>('select[name="email_template_id"]')!;
    select.value = "";
    select.dispatchEvent(new Event("change"));
    await flushPromises();

    expect(compose.selectedTemplateId.value).toBeNull();
    expect(compose.subject.value).toBe("Mine");
    expect(document.querySelector<HTMLButtonElement>('[data-compose-action="save"]')!.disabled).toBe(true);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("keeps the Save as dialog open with the reason, and lets a template notice be closed", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => (
      url.includes("/content")
        ? jsonResponse({}, 500)
        : jsonResponse({ ok: false, errors: { name: ["A template with this name already exists."] } }, 400)
    )));
    const { compose } = mountCard();
    await flushPromises();
    document.querySelector<HTMLButtonElement>('[data-compose-action="save-as"]')!.click();
    await flushPromises();
    const nameInput = document.querySelector<HTMLInputElement>(".modal input")!;
    nameInput.value = "Reminder";
    nameInput.dispatchEvent(new Event("input"));
    [...document.querySelectorAll<HTMLButtonElement>(".modal button")].find((button) => button.textContent === "Create")!.click();
    await flushPromises();

    expect(document.querySelector(".modal .alert-danger")!.textContent).toBe("A template with this name already exists.");

    compose.dialog.value = null;
    await compose.pickTemplate(7);
    await flushPromises();
    expect(document.querySelector(".modal")!.textContent).toContain("The template could not be loaded.");

    document.querySelector<HTMLButtonElement>(".modal .btn-close")!.click();
    await flushPromises();
    expect(document.querySelector(".modal")).toBeNull();
  });

  it("explains a rejected preview instead of showing stale output", async () => {
    const { compose } = mountCard();
    compose.previewError.value = "Template error: <bad>";
    await flushPromises();

    expect(iframe("Rendered HTML preview").srcdoc).toContain("Preview unavailable.");
    expect(iframe("Rendered text preview").srcdoc).toContain("Template error: &lt;bad&gt;");
  });

  it("offers Restore, Save and Save as only when the page supplies both save URLs", async () => {
    mountCard({ saveUrlTemplate: null, saveAsUrl: null });
    await flushPromises();

    expect(document.querySelector('[data-compose-action="save"]')).toBeNull();
    expect(document.querySelector('[data-compose-action="save-as"]')).toBeNull();
    expect(document.querySelector('[data-compose-action="restore"]')).toBeNull();
  });

  it("keeps Save and Restore disabled, saying why, until a template is loaded", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => (
      url.includes("/content")
        ? jsonResponse({ subject: "S", html_content: "<p>H</p>", text_content: "T" })
        : jsonResponse({ subject: "", html: "", text: "" })
    )));
    mountCard();
    await flushPromises();
    const save = document.querySelector<HTMLButtonElement>('[data-compose-action="save"]')!;
    const restore = document.querySelector<HTMLButtonElement>('[data-compose-action="restore"]')!;

    expect(save.disabled).toBe(true);
    expect(save.parentElement?.title).toBe("Select a template first, or use Save as.");
    expect(restore.disabled).toBe(true);
    expect(restore.parentElement?.title).toBe("Nothing to restore yet.");

    const select = document.querySelector<HTMLSelectElement>('select[name="email_template_id"]')!;
    select.value = "7";
    select.dispatchEvent(new Event("change"));
    await flushPromises();

    expect(document.querySelector<HTMLButtonElement>('[data-compose-action="save"]')!.disabled).toBe(false);
    expect(document.querySelector<HTMLButtonElement>('[data-compose-action="restore"]')!.disabled).toBe(false);
    expect(document.querySelector<HTMLInputElement>("#id_subject")!.value).toBe("S");
  });

  it("flags unsaved edits and brings back the saved content on Restore", async () => {
    const { compose } = mountCard({ initial: { values: { subject: "Subject", html: "", text: "" }, selectedTemplateId: 7, templateOptions: [{ id: 7, name: "T" }] } });
    compose.load({ subject: "Saved", html: "", text: "" }, 7);
    await flushPromises();
    const badge = () => document.querySelector("[data-compose-unsaved-badge]")!;
    expect(badge().classList.contains("d-none")).toBe(true);

    const subject = document.querySelector<HTMLInputElement>("#id_subject")!;
    subject.value = "Edited";
    subject.dispatchEvent(new Event("input"));
    await flushPromises();
    expect(badge().classList.contains("d-none")).toBe(false);

    document.querySelector<HTMLButtonElement>('[data-compose-action="restore"]')!.click();
    await flushPromises();
    expect(document.querySelector<HTMLInputElement>("#id_subject")!.value).toBe("Saved");
    expect(badge().classList.contains("d-none")).toBe(true);
  });

  const unused = { protected: false, can_change: true, membership_types: [], purpose: null };

  // Clicks Save on the template `name`, which the content API says is used as `uses` says.
  async function askToSave(uses: object, name = "Election template", props: Record<string, unknown> = {}) {
    const fetchMock = vi.fn(async (url: string) => jsonResponse(
      url.endsWith("/content") ? { uses } : { ok: true, id: 7, name },
    ));
    vi.stubGlobal("fetch", fetchMock);
    const { compose } = mountCard({ initial: { selectedTemplateId: 7, templateOptions: [{ id: 7, name }] } }, props);
    await flushPromises();
    document.querySelector<HTMLButtonElement>('[data-compose-action="save"]')!.click();
    await flushPromises();
    const dialog = document.querySelector<HTMLElement>(".modal")!;
    const posts = () => fetchMock.mock.calls.filter(([url]) => !url.endsWith("/content"));
    const press = async (label: string) => {
      [...dialog.querySelectorAll("button")].find((button) => button.textContent?.trim() === label)!.click();
      await flushPromises();
    };
    return { compose, dialog, posts, press };
  }

  it("names what relies on a standard mail before changing it for everyone", async () => {
    for (const [uses, sentence] of [
      [{ membership_types: ["Mirror"] }, "is the mail everyone gets when their Mirror request is approved."],
      [{ purpose: "rejected" }, "is the mail everyone gets when their request is rejected."],
      [{}, "is a mail Astra sends itself."],
    ] as const) {
      const { dialog, posts, press } = await askToSave({ ...unused, protected: true, ...uses }, "approved-for-mirrors");

      expect(dialog.querySelector(".modal-title")!.textContent).toBe("Change the standard mail?");
      expect(dialog.textContent).toContain(`approved-for-mirrors ${sentence}`);
      expect(dialog.textContent).toContain("There is no undo.");
      expect(posts()).toHaveLength(0);

      await press("Change for everyone");
      expect(posts()).toHaveLength(1);
      mounted.splice(0).forEach((wrapper) => wrapper.unmount());
      document.body.innerHTML = "";
    }
  });

  it("offers only a new template to someone who may not change the standard mail", async () => {
    const { compose, dialog, press } = await askToSave({ ...unused, protected: true, can_change: false });

    expect(dialog.textContent).toContain("You can't change this template");
    expect(dialog.textContent).toContain("It is one Astra sends itself. You can save it under another name.");
    expect(dialog.textContent).not.toContain("Change for everyone");

    await press("Save as new");
    expect(compose.dialog.value).toBe("save-as");
  });

  it("saves over a template nothing uses after confirmation and reports it in a dialog", async () => {
    const { compose, dialog, posts, press } = await askToSave(unused);

    expect(dialog.querySelector(".modal-title")!.textContent).toBe("Save changes to Election template?");
    expect(posts()).toHaveLength(0);
    await press("Save");

    expect(posts()).toHaveLength(1);
    expect(compose.dialog.value).toBeNull();
    const notice = document.querySelector<HTMLElement>(".modal")!;
    expect(notice.textContent).toContain("Template saved");
    [...notice.querySelectorAll("button")].find((button) => button.textContent === "OK")!.click();
    await flushPromises();
    expect(document.querySelector(".modal")).toBeNull();
  });

  it("asks for a name in the Save as dialog and keeps its form out of the page's form", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ ok: true, id: 9, name: "Reminder" }));
    vi.stubGlobal("fetch", fetchMock);
    const { compose } = mountCard();
    await flushPromises();

    document.querySelector<HTMLButtonElement>('[data-compose-action="save-as"]')!.click();
    await flushPromises();
    const dialog = document.querySelector<HTMLElement>(".modal")!;
    expect(dialog.textContent).toContain("Create a new template from the current subject and contents?");
    const nameInput = dialog.querySelector<HTMLInputElement>("input")!;
    expect(document.activeElement).toBe(nameInput);

    // A blank name is refused without a request.
    nameInput.value = "   ";
    nameInput.dispatchEvent(new Event("input"));
    [...dialog.querySelectorAll("button")].find((button) => button.textContent === "Create")!.click();
    await flushPromises();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(dialog.textContent).toContain("Enter a name for the new template.");

    nameInput.value = " Reminder ";
    nameInput.dispatchEvent(new Event("input"));
    [...dialog.querySelectorAll("button")].find((button) => button.textContent === "Create")!.click();
    await flushPromises();

    const body = (fetchMock.mock.calls[0] as unknown as [string, RequestInit])[1].body as FormData;
    expect(body.get("name")).toBe("Reminder");
    expect(compose.selectedTemplateId.value).toBe(9);
    expect(document.querySelector<HTMLSelectElement>('select[name="email_template_id"]')!.value).toBe("9");
  });

  it("posts the subject and bodies with the page's form", async () => {
    mountCard();
    await flushPromises();

    const data = new FormData(document.querySelector("form")!);
    expect(data.get("subject")).toBe("Subject");
    expect(data.get("html_content")).toBe("<p>HTML</p>");
    expect(data.get("text_content")).toBe("Text");
  });
});
