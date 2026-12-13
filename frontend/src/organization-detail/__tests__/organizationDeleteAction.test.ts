import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import { mountOrganizationDeleteAction } from "../../entrypoints/organizationDetail";
import OrganizationDeleteAction from "../OrganizationDeleteAction.vue";

const bootstrap = {
  apiUrl: "/api/v1/organizations/7/delete",
  doneUrl: "/organizations/",
  name: "Acme Org",
};

describe("OrganizationDeleteAction", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.unstubAllGlobals();
  });

  it("confirms, deletes through the API, and goes to the organizations list", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: true })));
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(OrganizationDeleteAction, { props: { bootstrap } });

    expect(wrapper.find("#organization-delete-modal").exists()).toBe(false);
    await wrapper.get("button").trigger("click");
    expect(wrapper.get("#organization-delete-modal").text()).toContain("Delete organization Acme Org?");
    await wrapper.get('[data-test="confirm-delete-organization"]').trigger("click");
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/organizations/7/delete",
      expect.objectContaining({ method: "POST", headers: expect.objectContaining({ "X-CSRFToken": "csrf-token" }) }),
    );
    expect(assign).toHaveBeenCalledWith("/organizations/");
  });

  it("keeps the dialog open with the error when deletion fails", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ ok: false, error: "Failed to remove the representative from the FreeIPA group." }), {
          status: 502,
        }),
      ),
    );
    const wrapper = mount(OrganizationDeleteAction, { props: { bootstrap } });

    await wrapper.get("button").trigger("click");
    await wrapper.get('[data-test="confirm-delete-organization"]').trigger("click");
    await flushPromises();

    expect(assign).not.toHaveBeenCalled();
    expect(wrapper.get("#organization-delete-modal .alert-danger").text()).toBe(
      "Failed to remove the representative from the FreeIPA group.",
    );
  });

  it("mounts from the header data attributes", () => {
    const root = document.createElement("div");
    root.setAttribute("data-organization-delete-root", "");
    root.setAttribute("data-organization-delete-api-url", bootstrap.apiUrl);
    root.setAttribute("data-organization-delete-done-url", bootstrap.doneUrl);
    root.setAttribute("data-organization-delete-name", bootstrap.name);
    document.body.appendChild(root);

    expect(mountOrganizationDeleteAction(root)).not.toBeNull();
    expect(root.textContent).toContain("Delete organization");
    expect(mountOrganizationDeleteAction(null)).toBeNull();
  });

  it("does not mount without its data attributes", () => {
    const root = document.createElement("div");
    root.setAttribute("data-organization-delete-root", "");
    document.body.appendChild(root);

    expect(mountOrganizationDeleteAction(root)).toBeNull();
  });
});
