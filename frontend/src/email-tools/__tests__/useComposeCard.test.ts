import { mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent } from "vue";

import { useComposeCard, type UseComposeCardOptions } from "../useComposeCard";

function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolvePromise!: (value: T) => void;
  const promise = new Promise<T>((resolve) => {
    resolvePromise = resolve;
  });
  return { promise, resolve: resolvePromise };
}

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), { status });
}

/** Runs the composable inside a component, as every page does, so it can clean up on unmount. */
function setupCompose(options: Partial<UseComposeCardOptions> = {}) {
  let compose!: ReturnType<typeof useComposeCard>;
  const wrapper = mount(defineComponent({
    setup() {
      compose = useComposeCard({
        previewUrl: () => "/api/v1/preview",
        saveUrlTemplate: "/api/v1/templates/__template_id__/edit",
        saveAsUrl: "/api/v1/templates/create",
        initial: { values: { subject: "Subject", html: "<p>HTML</p>", text: "Text" } },
        ...options,
      });
      return () => null;
    },
  }));
  return { compose, wrapper };
}

describe("useComposeCard", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("fills subject and bodies from the template content API when a template is picked", async () => {
    const fetchMock = vi.fn(async (url: string) => (
      url.includes("/content")
        ? jsonResponse({ subject: "Picked subject", html_content: "<p>Picked HTML</p>", text_content: "Picked text" })
        : jsonResponse({ subject: "", html: "", text: "" })
    ));
    vi.stubGlobal("fetch", fetchMock);
    const { compose } = setupCompose();
    expect(compose.restorable.value).toBe(false);

    compose.subject.value = "Edited";
    await compose.pickTemplate(7);

    expect(fetchMock).toHaveBeenCalledWith("/api/v1/email-tools/templates/7/content", expect.anything());
    expect(compose.selectedTemplateId.value).toBe(7);
    expect(compose.values()).toEqual({ subject: "Picked subject", html: "<p>Picked HTML</p>", text: "Picked text" });
    // The loaded template is the reference for the unsaved-changes badge and Restore.
    expect(compose.dirty.value).toBe(false);
    expect(compose.restorable.value).toBe(true);
    // The loaded template is previewed once, however long the debounce runs.
    await vi.advanceTimersByTimeAsync(100);
    expect(fetchMock.mock.calls.filter(([url]) => url === "/api/v1/preview")).toHaveLength(1);
  });

  it("reports a template that cannot be loaded in the notice, leaving the content alone", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 500 })));
    const { compose } = setupCompose();

    await compose.pickTemplate(7);

    expect(compose.notice.value).toEqual({
      title: "Template not loaded",
      message: "The template could not be loaded. Please try again.",
    });
    expect(compose.subject.value).toBe("Subject");
  });

  it("loads nothing when the template is cleared", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { compose } = setupCompose({ initial: { selectedTemplateId: 7 } });

    await compose.pickTemplate(null);

    expect(compose.selectedTemplateId.value).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("tracks unsaved changes against the baseline and restores it", () => {
    const { compose } = setupCompose();
    expect(compose.dirty.value).toBe(false);

    compose.html.value = "<p>Edited</p>";
    expect(compose.dirty.value).toBe(true);

    compose.restore();
    expect(compose.values()).toEqual({ subject: "Subject", html: "<p>HTML</p>", text: "Text" });
    expect(compose.dirty.value).toBe(false);
  });

  it("copies the HTML into the text as plain text", () => {
    const { compose } = setupCompose();
    compose.html.value = "<p>Hello <strong>you</strong></p>";

    compose.copyHtmlToText();

    expect(compose.text.value).toBe("Hello **you**");
  });

  it("posts the content and extra fields to the preview URL after an edit settles", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ subject: "S", html: "<p>Rendered</p>", text: "Rendered text" }));
    vi.stubGlobal("fetch", fetchMock);
    const { compose } = setupCompose({ extraPreviewFields: () => ({ name: "Board election" }) });

    compose.text.value = "Changed text";
    await vi.advanceTimersByTimeAsync(50);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    const body = init.body as FormData;
    expect(url).toBe("/api/v1/preview");
    expect(init.method).toBe("POST");
    expect(body.get("subject")).toBe("Subject");
    expect(body.get("text_content")).toBe("Changed text");
    expect(body.get("name")).toBe("Board election");
    expect(compose.preview.value).toEqual({ subject: "S", html: "<p>Rendered</p>", text: "Rendered text" });
  });

  it("keeps the preview for the newest edit when responses complete out of order", async () => {
    const first = deferred<Response>();
    const second = deferred<Response>();
    const fetchMock = vi.fn().mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    vi.stubGlobal("fetch", fetchMock);
    const { compose } = setupCompose();

    compose.text.value = "Older text";
    const older = compose.refreshPreview();
    compose.text.value = "Newest text";
    const newer = compose.refreshPreview();

    second.resolve(jsonResponse({ subject: "", html: "<p>Newest</p>", text: "Newest text" }));
    await newer;
    first.resolve(jsonResponse({ subject: "", html: "<p>Older</p>", text: "Older text" }));
    await older;

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(compose.preview.value.text).toBe("Newest text");
  });

  it("shows the server's reason when a preview is rejected, and ignores transient failures", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(jsonResponse({ ok: false, error: "Template error: bad tag" }, 400))
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce(jsonResponse({ subject: "", html: "<p>Fine</p>", text: "Fine" }));
    vi.stubGlobal("fetch", fetchMock);
    const { compose } = setupCompose({ initial: { preview: { subject: "", html: "<p>Old</p>", text: "Old" } } });

    await compose.refreshPreview();
    expect(compose.previewError.value).toBe("Template error: bad tag");

    await compose.refreshPreview();
    expect(compose.previewError.value).toBe("Template error: bad tag");

    await compose.refreshPreview();
    expect(compose.previewError.value).toBe("");
    expect(compose.preview.value.html).toBe("<p>Fine</p>");
  });

  it("saves the content to the selected template and makes it the new baseline", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ ok: true, id: 3, name: "Existing" }));
    vi.stubGlobal("fetch", fetchMock);
    const { compose } = setupCompose({ initial: { selectedTemplateId: 3 } });
    compose.subject.value = "New subject";
    compose.dialog.value = "save";

    await compose.save();

    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/templates/3/edit");
    expect((init.body as FormData).get("subject")).toBe("New subject");
    expect(compose.dialog.value).toBeNull();
    expect(compose.notice.value?.title).toBe("Template saved");
    expect(compose.dirty.value).toBe(false);
  });

  it("keeps the save dialog open with the server's reason when saving is rejected", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(
      { ok: false, errors: { html_content: ["Unknown tag."], __all__: ["Template syntax error."] } },
      400,
    )));
    const { compose } = setupCompose({ initial: { selectedTemplateId: 3 } });
    compose.subject.value = "New subject";
    compose.dialog.value = "save";

    await compose.save();

    expect(compose.dialog.value).toBe("save");
    expect(compose.dialogError.value).toContain("Unknown tag.");
    expect(compose.dirty.value).toBe(true);
    expect(compose.busy.value).toBe(false);
  });

  it("creates a template with Save as, lists it once and selects it", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ ok: true, id: 9, name: "Reminder" }));
    vi.stubGlobal("fetch", fetchMock);
    const onTemplateCreated = vi.fn();
    const { compose } = setupCompose({
      initial: { templateOptions: [{ id: 3, name: "Existing" }], selectedTemplateId: 3 },
      onTemplateCreated,
    });
    compose.subject.value = "Changed";
    compose.dialog.value = "save-as";

    await compose.saveAs("Reminder");

    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/templates/create");
    expect((init.body as FormData).get("name")).toBe("Reminder");
    expect((init.body as FormData).get("subject")).toBe("Changed");
    expect(compose.templateOptions.value).toEqual([{ id: 3, name: "Existing" }, { id: 9, name: "Reminder" }]);
    expect(compose.selectedTemplateId.value).toBe(9);
    expect(compose.dialog.value).toBeNull();
    expect(compose.notice.value).toEqual({
      title: "Template created",
      message: 'Created "Reminder" from the current subject and contents.',
    });
    expect(compose.dirty.value).toBe(false);
    expect(compose.restorable.value).toBe(true);
    expect(onTemplateCreated).toHaveBeenCalledWith(9);
  });

  it("keeps the Save as dialog open when the name is taken", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(
      { ok: false, errors: { name: ["A template with this name already exists."] } },
      400,
    )));
    const { compose } = setupCompose();
    compose.dialog.value = "save-as";

    await compose.saveAs("Taken");

    expect(compose.dialog.value).toBe("save-as");
    expect(compose.dialogError.value).toBe("A template with this name already exists.");
    expect(compose.templateOptions.value).toEqual([]);
  });

  it("loads server content as the new baseline, leaving the preview to the page that supplied it", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ subject: "", html: "<p>Loaded</p>", text: "Loaded" }));
    vi.stubGlobal("fetch", fetchMock);
    const { compose } = setupCompose();
    compose.subject.value = "Typed";

    compose.load({ subject: "Saved", html: "<p>Saved</p>", text: "Saved" }, 5);
    await vi.advanceTimersByTimeAsync(100);

    expect(compose.values().subject).toBe("Saved");
    expect(compose.selectedTemplateId.value).toBe(5);
    expect(compose.dirty.value).toBe(false);
    expect(compose.restorable.value).toBe(true);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("does not refresh after the page has gone", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ subject: "", html: "", text: "" }));
    vi.stubGlobal("fetch", fetchMock);
    const { compose, wrapper } = setupCompose();

    compose.html.value = "<p>Typed</p>";
    wrapper.unmount();
    await vi.advanceTimersByTimeAsync(100);

    expect(fetchMock).not.toHaveBeenCalled();
  });
});
