import { flushPromises } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import { mountOrganizationForm } from "../../entrypoints/organizationForm";

function shellRoot(attributes: Record<string, string>): HTMLElement {
  const root = document.createElement("div");
  root.setAttribute("data-organization-form-root", "");
  for (const [name, value] of Object.entries(attributes)) {
    root.setAttribute(name, value);
  }
  document.body.appendChild(root);
  return root;
}

const editAttributes = {
  "data-organization-form-mode": "edit",
  "data-organization-form-api-url": "/api/v1/organizations/7/edit/detail",
  "data-organization-form-submit-url": "/api/v1/organizations/7/edit",
  "data-organization-form-cancel-url": "/organization/7/",
  "data-organization-form-privacy-policy-url": "/privacy-policy/",
};

describe("mountOrganizationForm", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    document.body.innerHTML = "";
  });

  it("mounts the page from the shell's data attributes", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ok: false, error: "Not found." }), { status: 404 })));
    const root = shellRoot(editAttributes);

    const app = mountOrganizationForm(root);
    await flushPromises();

    expect(app).not.toBeNull();
    expect(root.querySelector("[data-organization-form-vue-root]")).not.toBeNull();
    expect(fetch).toHaveBeenCalledWith("/api/v1/organizations/7/edit/detail", expect.anything());
  });

  it("does not mount a create page without the membership request URL", () => {
    const root = shellRoot({ ...editAttributes, "data-organization-form-mode": "create" });

    expect(mountOrganizationForm(root)).toBeNull();
  });
});
