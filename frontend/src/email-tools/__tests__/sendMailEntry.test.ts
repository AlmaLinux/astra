import { afterEach, describe, expect, it, vi } from "vitest";

import { mountSendMailPage } from "../../entrypoints/sendMail";

function buildRoot(attributes: Record<string, string>): HTMLDivElement {
  const root = document.createElement("div");
  root.setAttribute("data-send-mail-root", "");
  for (const [key, value] of Object.entries(attributes)) {
    root.setAttribute(key, value);
  }
  document.body.appendChild(root);
  return root;
}

describe("sendMail entrypoint", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  const attributes = {
    "data-send-mail-detail-url": "/api/v1/email-tools/send-mail/detail",
    "data-send-mail-recipients-url": "/api/v1/email-tools/send-mail/recipients",
    "data-send-mail-send-url": "/api/v1/email-tools/send-mail/send",
    "data-send-mail-preview-url": "/api/v1/email-tools/send-mail/render-preview",
    "data-send-mail-template-save-url-template": "/api/v1/email-tools/templates/__template_id__/edit",
    "data-send-mail-template-save-as-url": "/api/v1/email-tools/templates/create",
    "data-send-mail-attachments-upload-url": "/api/v1/email-tools/send-mail/attachments",
  };

  it("mounts the send-mail shell, which loads its form from the API", () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(() => {})));

    const root = buildRoot(attributes);
    const app = mountSendMailPage(root);

    expect(app).not.toBeNull();
    expect(root.querySelector("[data-send-mail-vue-root]")?.textContent).toContain("Loading send mail form...");
    expect(fetch).toHaveBeenCalledWith("/api/v1/email-tools/send-mail/detail", expect.anything());
  });

  it("does not mount the send-mail shell without its detail API URL", () => {
    const { "data-send-mail-detail-url": _detailUrl, ...withoutDetailUrl } = attributes;
    expect(mountSendMailPage(buildRoot(withoutDetailUrl))).toBeNull();
  });
});
