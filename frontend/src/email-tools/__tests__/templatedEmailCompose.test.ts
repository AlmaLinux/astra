import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { afterEach, describe, expect, it, vi } from "vitest";

/** Loads the script and initialises the compose markup already in the document, as the Vue pages do. */
function loadTemplatedEmailComposeScript(): void {
  const scriptPath = resolve(process.cwd(), "../astra_app/core/static/core/js/templated_email.js");
  window.eval(readFileSync(scriptPath, "utf8"));
  window.TemplatedEmailComposeRegistry!.initAll(document);
}

function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolvePromise!: (value: T) => void;
  const promise = new Promise<T>((resolve) => {
    resolvePromise = resolve;
  });
  return { promise, resolve: resolvePromise };
}

describe("templated email compose", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    delete (window as Window & { TemplatedEmailComposePreview?: unknown }).TemplatedEmailComposePreview;
    delete (window as Window & { TemplatedEmailComposeRegistry?: unknown }).TemplatedEmailComposeRegistry;
  });

  it("reports outcomes in its own notice modal instead of a browser alert", async () => {
    document.body.innerHTML = `
      <div class="templated-email-compose" data-templated-email-compose>
        <select name="email_template_id">
          <option value="">(none)</option>
          <option value="7">Election template</option>
        </select>
        <input name="subject" value="">
        <textarea name="html_content"></textarea>
        <textarea name="text_content"></textarea>
        <div data-compose-modal="notice">
          <div class="modal"><h5 class="modal-title"></h5><div class="modal-body"></div></div>
        </div>
      </div>
    `;
    const shown: string[] = [];
    vi.stubGlobal("jQuery", Object.assign(
      (target: Element) => ({ modal: (action: string) => { if (action === "show") shown.push(target.textContent || ""); } }),
      { fn: { modal: vi.fn() } },
    ));
    vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 500 })));
    const alert = vi.spyOn(window, "alert").mockImplementation(() => {});
    loadTemplatedEmailComposeScript();
    const registry = (window as Window & { TemplatedEmailComposeRegistry?: { instances: Array<{ notify: (title: string, message: string) => void }> } }).TemplatedEmailComposeRegistry!;

    registry.instances[0].notify("Template created", "Created it.");
    expect(document.querySelector(".modal-title")?.textContent).toBe("Template created");
    expect(document.querySelector(".modal-body")?.textContent).toBe("Created it.");
    expect(shown).toHaveLength(1);

    const select = document.querySelector<HTMLSelectElement>('select[name="email_template_id"]')!;
    select.value = "7";
    select.dispatchEvent(new Event("change"));
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(document.querySelector(".modal-title")?.textContent).toBe("Template not loaded");
    expect(document.querySelector(".modal-body")?.textContent).toBe("The template could not be loaded. Please try again.");
    expect(shown).toHaveLength(2);
    expect(alert).not.toHaveBeenCalled();
  });

  it("fills subject and bodies from the template content API when a template is picked", async () => {
    document.body.innerHTML = `
      <div class="templated-email-compose" data-templated-email-compose>
        <select name="email_template_id">
          <option value="">(none)</option>
          <option value="7">Election template</option>
        </select>
        <input name="subject" value="">
        <textarea name="html_content"></textarea>
        <textarea name="text_content"></textarea>
      </div>
    `;
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({
      subject: "Picked subject",
      html_content: "<p>Picked HTML</p>",
      text_content: "Picked text",
    })));
    vi.stubGlobal("fetch", fetchMock);
    loadTemplatedEmailComposeScript();

    const select = document.querySelector<HTMLSelectElement>('select[name="email_template_id"]')!;
    select.value = "7";
    select.dispatchEvent(new Event("change"));
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(fetchMock).toHaveBeenCalledWith("/api/v1/email-tools/templates/7/content", expect.anything());
    expect(document.querySelector<HTMLInputElement>('[name="subject"]')!.value).toBe("Picked subject");
    expect(document.querySelector<HTMLTextAreaElement>('[name="html_content"]')!.value).toBe("<p>Picked HTML</p>");
    expect(document.querySelector<HTMLTextAreaElement>('[name="text_content"]')!.value).toBe("Picked text");
  });

  it("keeps Save and Restore disabled, saying why, until a template is loaded", async () => {
    document.body.innerHTML = `
      <div class="templated-email-compose" data-templated-email-compose>
        <select name="email_template_id">
          <option value="">(none)</option>
          <option value="7">Election template</option>
        </select>
        <input name="subject" value="">
        <textarea name="html_content"></textarea>
        <textarea name="text_content"></textarea>
        <span class="d-inline-block" data-ready-title="Restore last saved content"><button type="button" data-compose-action="restore" disabled>Restore</button></span>
        <span class="d-inline-block" data-ready-title="Save to selected template"><button type="button" data-compose-action="save">Save</button></span>
      </div>
    `;
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ subject: "S", html_content: "<p>H</p>", text_content: "T" }))));
    loadTemplatedEmailComposeScript();

    const save = document.querySelector<HTMLButtonElement>('[data-compose-action="save"]')!;
    const restore = document.querySelector<HTMLButtonElement>('[data-compose-action="restore"]')!;
    expect(save.disabled).toBe(true);
    expect(save.parentElement?.title).toBe("Select a template first, or use Save as.");
    expect(restore.disabled).toBe(true);
    expect(restore.parentElement?.title).toBe("Nothing to restore yet.");

    const select = document.querySelector<HTMLSelectElement>('select[name="email_template_id"]')!;
    select.value = "7";
    select.dispatchEvent(new Event("change"));
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(save.disabled).toBe(false);
    expect(save.parentElement?.title).toBe("Save to selected template");
    expect(restore.disabled).toBe(false);
    expect(restore.parentElement?.title).toBe("Restore last saved content");
  });

  it("closes the save confirmation modal when the save form is confirmed", () => {
    document.body.innerHTML = `
      <form id="election-edit-form">
        <div class="templated-email-compose" data-templated-email-compose>
          <select name="email_template_id">
            <option value="7" selected>Election template</option>
          </select>
          <input name="subject" value="Subject">
          <textarea name="html_content"><p>HTML</p></textarea>
          <textarea name="text_content">Text</textarea>
          <button type="button" data-compose-action="save">Save</button>
          <div data-compose-modal="save">
            <div class="modal">
              <form>
                <button type="submit">Save</button>
              </form>
            </div>
          </div>
          <div data-compose-preview="html"><iframe data-compose-preview-iframe="1"></iframe></div>
          <div data-compose-preview="text"><iframe data-compose-preview-iframe="1"></iframe></div>
        </div>
      </form>
    `;

    const modalActions: string[] = [];
    const jquery = Object.assign(
      (target: Element) => ({
        modal: (action: string) => {
          modalActions.push(action);
          target.classList.toggle("show", action === "show");
        },
      }),
      { fn: { modal: vi.fn() } },
    );
    vi.stubGlobal("jQuery", jquery);

    loadTemplatedEmailComposeScript();

    const modal = document.querySelector<HTMLElement>('[data-compose-modal="save"] .modal');
    const saveButton = document.querySelector<HTMLButtonElement>('[data-compose-action="save"]');
    const modalSaveButton = modal?.querySelector<HTMLButtonElement>('button[type="submit"]');

    saveButton?.click();
    modalSaveButton?.click();

    expect(modalActions).toEqual(["show", "hide"]);
    expect(modal?.classList.contains("show")).toBe(false);
  });

  it("keeps the preview for the newest text edit when render responses complete out of order", async () => {
    document.body.innerHTML = `
      <div class="templated-email-compose" data-templated-email-compose data-compose-preview-url="/elections/1/email/render-preview/">
        <input name="subject" value="Subject">
        <textarea name="html_content">First HTML</textarea>
        <textarea name="text_content">First text</textarea>
        <div data-compose-preview="html"><iframe data-compose-preview-iframe="1"></iframe></div>
        <div data-compose-preview="text"><iframe data-compose-preview-iframe="1"></iframe></div>
      </div>
    `;
    const firstResponse = deferred<Response>();
    const secondResponse = deferred<Response>();
    const fetchMock = vi.fn()
      .mockReturnValueOnce(firstResponse.promise)
      .mockReturnValueOnce(secondResponse.promise);
    vi.stubGlobal("fetch", fetchMock);

    loadTemplatedEmailComposeScript();

    const textArea = document.querySelector<HTMLTextAreaElement>('textarea[name="text_content"]');
    const registry = window as Window & {
      TemplatedEmailComposePreview?: { refreshPreview?: (compose: unknown) => Promise<void> };
    };
    const compose = window.TemplatedEmailComposeRegistry!.getAll()[0];

    expect(compose).toBeDefined();

    textArea!.value = "Older text";
    const olderPreview = registry.TemplatedEmailComposePreview?.refreshPreview?.(compose);

    textArea!.value = "Newest text";
    const newerPreview = registry.TemplatedEmailComposePreview?.refreshPreview?.(compose);

    secondResponse.resolve({
      ok: true,
      json: async () => ({ html: "<p>Newest HTML</p>", text: "Newest text" }),
    } as Response);
    await newerPreview;

    firstResponse.resolve({
      ok: true,
      json: async () => ({ html: "<p>Older HTML</p>", text: "Older text" }),
    } as Response);
    await olderPreview;

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(document.querySelector<HTMLIFrameElement>('[data-compose-preview="text"] iframe')?.srcdoc).toContain("Newest text");
  });

  it("refreshes the rendered text sample after typing without saving the draft", async () => {
    vi.useFakeTimers();
    document.body.innerHTML = `
      <div class="templated-email-compose" data-templated-email-compose data-compose-preview-url="/elections/1/email/render-preview/">
        <input name="subject" value="Subject">
        <textarea name="html_content">HTML</textarea>
        <textarea name="text_content">Original text</textarea>
        <div data-compose-preview="html"><iframe data-compose-preview-iframe="1"></iframe></div>
        <div data-compose-preview="text"><iframe data-compose-preview-iframe="1"></iframe></div>
      </div>
    `;
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ html: "<p>Rendered HTML</p>", text: "Rendered text" }),
    });
    vi.stubGlobal("fetch", fetchMock);

    loadTemplatedEmailComposeScript();

    const textArea = document.querySelector<HTMLTextAreaElement>('textarea[name="text_content"]');
    textArea!.value = "Changed text";
    textArea?.dispatchEvent(new Event("input", { bubbles: true }));
    await vi.advanceTimersByTimeAsync(50);

    const request = fetchMock.mock.calls[0]?.[1] as RequestInit;
    const body = request.body as FormData;

    expect(fetchMock).toHaveBeenCalledWith("/elections/1/email/render-preview/", expect.objectContaining({ method: "POST" }));
    expect(body.get("text_content")).toBe("Changed text");
    expect(document.querySelector<HTMLIFrameElement>('[data-compose-preview="text"] iframe')?.srcdoc).toContain("Rendered text");
  });

  it("shows markup in the text preview literally instead of interpreting it", async () => {
    vi.useFakeTimers();
    document.body.innerHTML = `
      <div class="templated-email-compose" data-templated-email-compose data-compose-preview-url="/elections/1/email/render-preview/">
        <input name="subject" value="Subject">
        <textarea name="html_content">HTML</textarea>
        <textarea name="text_content">Text</textarea>
        <div data-compose-preview="html"><iframe data-compose-preview-iframe="1"></iframe></div>
        <div data-compose-preview="text"><iframe data-compose-preview-iframe="1"></iframe></div>
      </div>
    `;
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({ html: "<p>HTML</p>", text: "<b>x</b> & more" }),
      }),
    );

    loadTemplatedEmailComposeScript();

    document
      .querySelector<HTMLTextAreaElement>('textarea[name="text_content"]')
      ?.dispatchEvent(new Event("input", { bubbles: true }));
    await vi.advanceTimersByTimeAsync(50);

    const srcdoc = document.querySelector<HTMLIFrameElement>('[data-compose-preview="text"] iframe')?.srcdoc;
    expect(srcdoc).toContain("&lt;b&gt;x&lt;/b&gt; &amp; more");
    expect(srcdoc).not.toContain("<b>x</b>");
  });

  it("highlights Django tags and comments as well as variables in both editors", () => {
    type Overlay = { token: (stream: unknown, state?: unknown) => string | null };
    type Stream = { pos: number; start: number; eol: () => boolean; current: () => string };

    // The real CodeMirror StringStream drives the overlay exactly as the editor would.
    window.eval(readFileSync(resolve(process.cwd(), "../astra_app/core/static/core/vendor/codemirror/codemirror.min.js"), "utf8"));
    // eval above defines the global; Window has no CodeMirror property.
    const { StringStream } = (window as unknown as { CodeMirror: { StringStream: new (line: string) => Stream } }).CodeMirror;

    const overlays: Overlay[] = [];
    const fakeEditor = () => ({
      addOverlay: (overlay: Overlay) => overlays.push(overlay),
      on: vi.fn(),
      save: vi.fn(),
      refresh: vi.fn(),
      getValue: () => "",
      setValue: vi.fn(),
    });
    vi.stubGlobal("CodeMirror", { fromTextArea: fakeEditor, helpers: {} });
    document.body.innerHTML = `
      <div class="templated-email-compose" data-templated-email-compose>
        <input name="subject" value="">
        <textarea name="html_content"></textarea>
        <textarea name="text_content"></textarea>
      </div>
    `;
    loadTemplatedEmailComposeScript();

    const tokenize = (overlay: Overlay, line: string): Array<[string, string | null]> => {
      const stream = new StringStream(line);
      const tokens: Array<[string, string | null]> = [];
      while (!stream.eol()) {
        stream.start = stream.pos;
        const style = overlay.token(stream);
        tokens.push([stream.current(), style]);
      }
      return tokens;
    };

    expect(overlays).toHaveLength(2);
    for (const overlay of overlays) {
      expect(tokenize(overlay, "<p>{% if name %}Hi {{ name }}{# note #}</p>")).toEqual([
        ["<p>", null],
        ["{% if name %}", "django-tag"],
        ["Hi ", null],
        ["{{ name }}", "mustache"],
        ["{# note #}", "django-comment"],
        ["</p>", null],
      ]);
    }
  });

});
