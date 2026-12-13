import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";
import { defineComponent, h, ref } from "vue";

import { useComposeSaveHandlers } from "../compose-actions";

describe("useComposeSaveHandlers", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("confirms a new template in the compose notice modal instead of a browser alert", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ok: true, id: 9, name: "Reminder" }))));
    const alert = vi.spyOn(window, "alert").mockImplementation(() => {});
    const host = mount(defineComponent({
      setup() {
        useComposeSaveHandlers({ templateOptions: ref([]), selectedTemplateId: ref(null) });
        return () => null;
      },
    }));
    const container = document.createElement("div");
    container.dataset.composeSaveAsUrl = "/api/v1/email-tools/templates/create";
    const compose = {
      container,
      getValues: () => ({ subject: "S", html: "H", text: "T" }),
      notify: vi.fn(),
      setTemplateId: vi.fn(),
      markBaseline: vi.fn(),
      setRestoreEnabled: vi.fn(),
    };

    document.dispatchEvent(new CustomEvent("templated-email-compose:save-as-confirmed", { detail: { instance: compose, name: "Reminder" } }));
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(compose.notify).toHaveBeenCalledWith("Template created", 'Created "Reminder" from the current subject and contents.');
    expect(alert).not.toHaveBeenCalled();
    host.unmount();
  });

  it("saves through the template APIs and lists a new template once, selected", async () => {
    const fetchMock = vi.fn(async (url: string) => new Response(JSON.stringify(
      url.endsWith("/create") ? { ok: true, id: 9, name: "Reminder" } : { ok: true, id: 3, name: "Existing" },
    )));
    vi.stubGlobal("fetch", fetchMock);
    const templateOptions = ref([{ id: 3, name: "Existing" }]);
    const selectedTemplateId = ref<number | null>(3);
    const host = mount(defineComponent({
      setup() {
        useComposeSaveHandlers({ templateOptions, selectedTemplateId });
        return () => h("select", { name: "email_template_id" }, templateOptions.value.map((option) => (
          h("option", { key: option.id, value: option.id, selected: option.id === selectedTemplateId.value }, option.name)
        )));
      },
    }), { attachTo: document.body });
    // ComposeCard renders its save URL props onto the compose container.
    const container = host.element.parentElement!;
    container.dataset.composeSaveUrlTemplate = "/custom/__template_id__/edit";
    container.dataset.composeSaveAsUrl = "/custom/create";
    const compose = {
      container,
      getTemplateId: () => "3",
      getValues: () => ({ subject: "S", html: "H", text: "T" }),
      notify: vi.fn(),
      markBaseline: vi.fn(),
      setRestoreEnabled: vi.fn(),
      setTemplateId: vi.fn(),
    };

    document.dispatchEvent(new CustomEvent("templated-email-compose:save-confirmed", { detail: { instance: compose } }));
    await flushPromises();
    const [saveUrl, saveInit] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(saveUrl).toBe("/custom/3/edit");
    expect((saveInit.body as FormData).get("subject")).toBe("S");
    expect((saveInit.body as FormData).has("name")).toBe(false);
    expect(compose.markBaseline).toHaveBeenCalledTimes(1);

    document.dispatchEvent(new CustomEvent("templated-email-compose:save-as-confirmed", { detail: { instance: compose, name: "Reminder" } }));
    await flushPromises();
    const [saveAsUrl, saveAsInit] = fetchMock.mock.calls[1] as unknown as [string, RequestInit];
    expect(saveAsUrl).toBe("/custom/create");
    expect((saveAsInit.body as FormData).get("name")).toBe("Reminder");
    expect((saveAsInit.body as FormData).get("html_content")).toBe("H");

    const options = host.findAll("option");
    expect(options.map((option) => option.text())).toEqual(["Existing", "Reminder"]);
    expect((host.element as HTMLSelectElement).value).toBe("9");
    expect(compose.setTemplateId).toHaveBeenCalledWith("9");
    expect(compose.setRestoreEnabled).toHaveBeenCalledWith(true);
    expect(compose.markBaseline).toHaveBeenCalledTimes(2);
    host.unmount();
  });

  it("reports why the editor API refused a new template", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(
      JSON.stringify({ ok: false, errors: { name: ["A template with this name already exists."] } }),
      { status: 400 },
    )));
    const host = mount(defineComponent({
      setup() {
        useComposeSaveHandlers({ templateOptions: ref([]), selectedTemplateId: ref(null) });
        return () => null;
      },
    }));
    const container = document.createElement("div");
    container.dataset.composeSaveAsUrl = "/api/v1/email-tools/templates/create";
    const compose = { container, getValues: () => ({ subject: "S", html: "H", text: "T" }), notify: vi.fn() };

    document.dispatchEvent(new CustomEvent("templated-email-compose:save-as-confirmed", { detail: { instance: compose, name: "Taken" } }));
    await flushPromises();

    expect(compose.notify).toHaveBeenCalledWith("Template not created", "A template with this name already exists.");
    host.unmount();
  });
});
