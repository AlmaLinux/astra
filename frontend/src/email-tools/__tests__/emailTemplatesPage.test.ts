import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import { expectBroughtIntoView, watchScroll } from "../../shared/__tests__/confirmationSupport";
import EmailTemplatesPage from "../EmailTemplatesPage.vue";
import type { EmailTemplatesBootstrap } from "../types";

const bootstrap: EmailTemplatesBootstrap = {
  apiUrl: "/api/v1/email-tools/templates/detail",
  createUrl: "/email-tools/templates/new/",
  editUrlTemplate: "/email-tools/templates/__template_id__/",
  deleteUrlTemplate: "/api/v1/email-tools/templates/__template_id__/delete",
};

const listed = {
  templates: [
    { id: 1, name: "editable-template", description: "Editable", is_locked: false },
    { id: 2, name: "locked-template", description: "Locked", is_locked: true },
  ],
};

// Serves the list from the detail API and routes everything else through `onPost`.
function stubApi(onPost: (url: string) => Response, refreshed = listed): ReturnType<typeof vi.fn> {
  let loads = 0;
  const fetchMock = vi.fn(async (url: string) => {
    if (url === bootstrap.apiUrl) {
      loads += 1;
      return new Response(JSON.stringify(loads === 1 ? listed : refreshed));
    }
    return onPost(url);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function postCalls(fetchMock: ReturnType<typeof vi.fn>): Array<[string, RequestInit]> {
  return (fetchMock.mock.calls as Array<[string, RequestInit]>).filter(([url]) => url !== bootstrap.apiUrl);
}

describe("EmailTemplatesPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("loads the templates table from the API", async () => {
    stubApi(() => new Response("{}", { status: 500 }));

    const wrapper = mount(EmailTemplatesPage, { props: { bootstrap } });
    expect(wrapper.text()).toContain("Loading email templates...");
    await flushPromises();

    expect(wrapper.text()).toContain("Email templates");
    expect(wrapper.find('a[href="/email-tools/templates/new/"]').text()).toContain("New template");
    expect(wrapper.find('a[href="/email-tools/templates/1/"]').exists()).toBe(true);
    expect(wrapper.text()).toContain("editable-template");
    expect(wrapper.text()).toContain("Locked");
    const lockedDelete = wrapper.get("button[disabled]");
    expect(lockedDelete.text()).toBe("Delete");
    expect(lockedDelete.element.parentElement?.getAttribute("title")).toBe("This template is referenced by the app configuration and cannot be deleted.");
  });

  it("says so when the templates cannot be loaded", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 500 })));

    const wrapper = mount(EmailTemplatesPage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("Unable to load email templates right now.");
    expect(wrapper.text()).not.toContain("Loading email templates...");
  });

  it("says that there are no templates yet", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ templates: [] }))));

    const wrapper = mount(EmailTemplatesPage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.get("tbody").text()).toBe("No templates yet.");
  });

  it("keeps the template when the delete dialog is cancelled", async () => {
    const fetchMock = stubApi(() => new Response("{}", { status: 500 }));
    const wrapper = mount(EmailTemplatesPage, { props: { bootstrap } });
    await flushPromises();

    await wrapper.get('button[title="Delete this template"]:not([disabled])').trigger("click");
    await wrapper.get("#email-template-delete-modal .modal-footer button:not(.btn-danger)").trigger("click");

    expect(wrapper.find("#email-template-delete-modal").exists()).toBe(false);
    expect(postCalls(fetchMock)).toHaveLength(0);
  });

  it("deletes a template through the API after confirming in the modal", async () => {
    const fetchMock = stubApi(
      () => new Response(JSON.stringify({ ok: true })),
      { templates: [{ id: 2, name: "locked-template", description: "Locked", is_locked: true }] },
    );

    const scroll = watchScroll();
    const wrapper = mount(EmailTemplatesPage, { props: { bootstrap }, attachTo: document.body });
    await flushPromises();
    expect(wrapper.find("#email-template-delete-modal").exists()).toBe(false);

    await wrapper.get('button[title="Delete this template"]:not([disabled])').trigger("click");
    const modal = wrapper.get("#email-template-delete-modal");
    expect(modal.text()).toContain("editable-template");

    await modal.get("button.btn-danger").trigger("click");
    await flushPromises();

    const [[url, init]] = postCalls(fetchMock) as [[string, RequestInit]];
    expect(url).toBe("/api/v1/email-tools/templates/1/delete");
    expect(init.method).toBe("POST");
    expect((init.headers as Record<string, string>)["X-CSRFToken"]).toBe("csrf-token");
    expect(wrapper.find("#email-template-delete-modal").exists()).toBe(false);
    expect(wrapper.text()).toContain("Deleted template: editable-template.");
    expectBroughtIntoView(wrapper.get(".alert-success").element, scroll);
    expect(wrapper.findAll("tbody tr")).toHaveLength(1);
  });

  it("keeps the template and shows why the API refused to delete it", async () => {
    stubApi(() => new Response(
      JSON.stringify({ ok: false, error: "This template is in use and cannot be deleted." }),
      { status: 400 },
    ));

    const wrapper = mount(EmailTemplatesPage, { props: { bootstrap } });
    await flushPromises();
    await wrapper.get('button[title="Delete this template"]:not([disabled])').trigger("click");
    await wrapper.get("#email-template-delete-modal button.btn-danger").trigger("click");
    await flushPromises();

    expect(wrapper.get("#email-template-delete-modal .alert-danger").text()).toBe("This template is in use and cannot be deleted.");
    expect(wrapper.text()).toContain("editable-template");
  });
});
