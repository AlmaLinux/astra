import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import OrganizationDeleteAction from "../OrganizationDeleteAction.vue";

const bootstrap = {
  apiUrl: "/api/v1/organizations/7/delete",
  doneUrl: "/organizations/",
  name: "Acme Org",
  hasMembership: true,
};

describe("OrganizationDeleteAction", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("warns of an ending membership only when there is one", async () => {
    const dialogText = async (hasMembership: boolean) => {
      const wrapper = mount(OrganizationDeleteAction, { props: { bootstrap: { ...bootstrap, hasMembership } } });
      await wrapper.get("button").trigger("click");
      return wrapper.get("#organization-delete-modal").text();
    };

    expect(await dialogText(true)).toContain("This will terminate the membership");
    const without = await dialogText(false);
    expect(without).not.toContain("membership");
    expect(without).toContain("This cannot be undone.");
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

  it("deletes nothing when the dialog is cancelled", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(OrganizationDeleteAction, { props: { bootstrap } });
    await wrapper.get("button").trigger("click");

    await wrapper.findAll("#organization-delete-modal button").find((button) => button.text() === "Cancel")!.trigger("click");

    expect(wrapper.find("#organization-delete-modal").exists()).toBe(false);
    expect(fetchMock).not.toHaveBeenCalled();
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
});
