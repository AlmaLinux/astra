import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import { expectBroughtIntoView, watchScroll } from "../../shared/__tests__/confirmationSupport";
import MailImagesPage from "../MailImagesPage.vue";
import type { MailImagesBootstrap } from "../types";

const bootstrap: MailImagesBootstrap = {
  apiUrl: "/api/v1/email-tools/images/detail",
  uploadUrl: "/api/v1/email-tools/images/upload",
  deleteUrl: "/api/v1/email-tools/images/delete",
};

const initialPayload = {
  mail_images_prefix: "mail-images/",
  example_image_url: "https://cdn.example/mail-images/path/to/image.png",
  can_edit_system_templates: false,
  images: [
    { key: "mail-images/logo.png", relative_key: "logo.png", url: "https://cdn.example/mail-images/logo.png", size_bytes: 123, modified_at: "2026-01-01T00:00:00+00:00", used_by_system_email: false },
  ],
};

const refreshedPayload = {
  ...initialPayload,
  images: [
    ...initialPayload.images,
    { key: "mail-images/logos/new.png", relative_key: "logos/new.png", url: "https://cdn.example/mail-images/logos/new.png", size_bytes: 9, modified_at: "2026-01-02T00:00:00+00:00", used_by_system_email: false },
  ],
};

// Serves the listing from the detail API (the refreshed one after the first load) and routes posts to `onPost`.
function stubApi(onPost: (url: string) => Response, refreshed: object = refreshedPayload): ReturnType<typeof vi.fn> {
  let loads = 0;
  const fetchMock = vi.fn(async (url: string) => {
    if (url === bootstrap.apiUrl) {
      loads += 1;
      return new Response(JSON.stringify(loads === 1 ? initialPayload : refreshed));
    }
    return onPost(url);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function postCalls(fetchMock: ReturnType<typeof vi.fn>): Array<[string, RequestInit]> {
  return (fetchMock.mock.calls as Array<[string, RequestInit]>).filter(([url]) => url !== bootstrap.apiUrl);
}

describe("MailImagesPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("loads the image instructions, upload form, and stored images from the API", async () => {
    stubApi(() => new Response("{}", { status: 500 }));

    const wrapper = mount(MailImagesPage, { props: { bootstrap } });
    expect(wrapper.text()).toBe("Loading images...");
    await flushPromises();

    expect(wrapper.text()).toContain("How to use images in email templates");
    expect(wrapper.text()).toContain(`<img src="{% inline_image 'https://cdn.example/mail-images/path/to/image.png' %}" />`);
    expect(wrapper.find("#mail-images-upload-files").exists()).toBe(true);
    expect(wrapper.text()).toContain("mail-images/");
    expect(wrapper.text()).toContain("logo.png");
    expect(wrapper.text()).toContain("File name");
    expect(wrapper.text()).toContain("123 B");
    expect(wrapper.text()).not.toContain("load post_office");
    expect(wrapper.text()).toContain("Jan 1, 2026, 00:00:00 UTC");
    expect(wrapper.find('a[href="https://cdn.example/mail-images/logo.png"]').exists()).toBe(true);
  });

  it("copies an image's address and rounds sizes to kilobytes", async () => {
    const writeText = vi.fn(async () => {});
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    const large = { ...initialPayload.images[0]!, size_bytes: 1014 };
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ...initialPayload, images: [large] }))));

    const wrapper = mount(MailImagesPage, { props: { bootstrap } });
    await flushPromises();
    expect(wrapper.text()).toContain("1 KB");

    await wrapper.findAll("button").find((button) => button.text() === "Copy")!.trigger("click");
    await flushPromises();

    expect(writeText).toHaveBeenCalledWith("https://cdn.example/mail-images/logo.png");
    expect(wrapper.findAll("button").some((button) => button.text() === "Copied")).toBe(true);
  });

  it("says why an image of Astra's own emails can't be deleted, to those who may not change it", async () => {
    const used = { ...initialPayload.images[0]!, used_by_system_email: true };
    const other = { ...used, key: "mail-images/news.png", relative_key: "news.png", used_by_system_email: false };
    const reason = "Astra's own emails use this image. Changing it needs the system email template permission.";

    async function rows(canEdit: boolean) {
      const payload = { ...initialPayload, can_edit_system_templates: canEdit, images: [used, other] };
      vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(payload))));
      const wrapper = mount(MailImagesPage, { props: { bootstrap } });
      await flushPromises();
      return wrapper.findAll("tbody tr").map((row) => ({
        saysWhy: row.text().includes(reason),
        deletable: row.findAll("button").find((button) => button.text() === "Delete")!.attributes("disabled") === undefined,
      }));
    }

    expect(await rows(false)).toEqual([{ saysWhy: true, deletable: false }, { saysWhy: false, deletable: true }]);
    expect(await rows(true)).toEqual([{ saysWhy: false, deletable: true }, { saysWhy: false, deletable: true }]);
  });

  it("says so when the images cannot be listed", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 500 })));

    const wrapper = mount(MailImagesPage, { props: { bootstrap } });
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("Unable to load images right now.");
    expect(wrapper.find("#mail-images-upload-files").exists()).toBe(false);
  });

  it("uploads through the API, reports the count and refreshes the list", async () => {
    const fetchMock = stubApi(() => new Response(JSON.stringify({ ok: true })));

    const wrapper = mount(MailImagesPage, { props: { bootstrap } });
    await flushPromises();
    await wrapper.get("#mail-images-upload-path").setValue("logos");
    await wrapper.get("#mail-images-overwrite").setValue(true);
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    const [[url, init]] = postCalls(fetchMock) as [[string, RequestInit]];
    expect(url).toBe("/api/v1/email-tools/images/upload");
    expect((init.headers as Record<string, string>)["X-CSRFToken"]).toBe("csrf-token");
    const body = init.body as FormData;
    expect(body.get("upload_path")).toBe("logos");
    expect(body.get("overwrite")).toBe("1");
    expect(wrapper.get(".alert-success").text()).toBe("Uploaded image.");
    expect(wrapper.text()).toContain("logos/new.png");
    expect((wrapper.get("#mail-images-upload-path").element as HTMLInputElement).value).toBe("");
  });

  it("shows the refusal next to the file field and keeps the form filled in", async () => {
    stubApi(() => new Response(JSON.stringify({
      ok: false,
      errors: { file: ["bad.txt: Invalid image file."] },
    }), { status: 400 }));

    const wrapper = mount(MailImagesPage, { props: { bootstrap } });
    await flushPromises();
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(wrapper.get("#mail-images-upload-files").element.parentElement?.textContent).toContain("bad.txt: Invalid image file.");
    expect(wrapper.get("label[for='mail-images-upload-files']").text()).toBe("File");
    expect(wrapper.find(".alert-success").exists()).toBe(false);
    expect(wrapper.get("#mail-images-upload-files").attributes("multiple")).toBeUndefined();
  });

  it("says why an upload was refused outright", async () => {
    stubApi(() => new Response(JSON.stringify({ ok: false, error: "Permission denied." }), { status: 403 }));
    const wrapper = mount(MailImagesPage, { props: { bootstrap } });
    await flushPromises();

    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("Permission denied.");
    expect(wrapper.find(".alert-success").exists()).toBe(false);
  });

  it("keeps the image when the delete dialog is cancelled", async () => {
    const fetchMock = stubApi(() => new Response("{}", { status: 500 }));
    const wrapper = mount(MailImagesPage, { props: { bootstrap } });
    await flushPromises();

    await wrapper.get('[title="Delete this image"] button').trigger("click");
    await wrapper.get("#delete-mail-image-modal .modal-footer button:not(.btn-danger)").trigger("click");

    expect(wrapper.find("#delete-mail-image-modal").exists()).toBe(false);
    expect(postCalls(fetchMock)).toHaveLength(0);
  });

  it("deletes an image from a Vue-controlled modal", async () => {
    const fetchMock = stubApi(() => new Response(JSON.stringify({ ok: true })), { ...initialPayload, images: [] });

    const wrapper = mount(MailImagesPage, { props: { bootstrap } });
    await flushPromises();
    expect(wrapper.find("#delete-mail-image-modal").exists()).toBe(false);
    await wrapper.get('[title="Delete this image"] button').trigger("click");
    await wrapper.get("#delete-mail-image-modal button.btn-danger").trigger("click");
    await flushPromises();

    const [[url, init]] = postCalls(fetchMock) as [[string, RequestInit]];
    expect(url).toBe("/api/v1/email-tools/images/delete");
    expect((init.body as FormData).get("key")).toBe("mail-images/logo.png");
    expect(wrapper.find("#delete-mail-image-modal").exists()).toBe(false);
    expect(wrapper.get(".alert-success").text()).toBe("Deleted image.");
    expect(wrapper.text()).toContain("No images found.");
  });

  it("shows the same confirmation again, in view and with the focus", async () => {
    const scroll = watchScroll();
    stubApi(() => new Response(JSON.stringify({ ok: true })));
    const wrapper = mount(MailImagesPage, { props: { bootstrap }, attachTo: document.body });
    await flushPromises();
    const deleteFirst = async () => {
      await wrapper.get('[title="Delete this image"] button').trigger("click");
      await wrapper.get("#delete-mail-image-modal button.btn-danger").trigger("click");
      await flushPromises();
      return wrapper.get(".alert-success").element;
    };

    const first = await deleteFirst();
    expectBroughtIntoView(first, scroll);
    const second = await deleteFirst();
    expectBroughtIntoView(second, scroll);

    // A new element inside the same live region, so it is announced again.
    expect(second).not.toBe(first);
    expect(second.parentElement!.getAttribute("role")).toBe("status");
    wrapper.unmount();
  });

  it("keeps the delete modal open with the API's refusal inside it", async () => {
    stubApi(() => new Response(JSON.stringify({ ok: false, error: "Image is still referenced." }), { status: 400 }));

    const wrapper = mount(MailImagesPage, { props: { bootstrap } });
    await flushPromises();
    await wrapper.get('[title="Delete this image"] button').trigger("click");
    await wrapper.get("#delete-mail-image-modal button.btn-danger").trigger("click");
    await flushPromises();

    expect(wrapper.get("#delete-mail-image-modal .alert-danger").text()).toBe("Image is still referenced.");
    expect(wrapper.find(".alert-success").exists()).toBe(false);
  });
});
