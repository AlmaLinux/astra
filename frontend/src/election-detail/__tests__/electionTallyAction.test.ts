import { mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import ElectionTallyAction from "../ElectionTallyAction.vue";

const props = {
  apiUrl: "/api/v1/elections/1/tally",
  electionName: "Board election",
};

function flushPromises(): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, 0);
  });
}

describe("ElectionTallyAction", () => {
  afterEach(() => {
    document.cookie = "";
    vi.restoreAllMocks();
  });

  it("opens the modal and requires matching confirmation", async () => {
    const wrapper = mount(ElectionTallyAction, {
      props,
    });

    await wrapper.get("button.btn-primary").trigger("click");

    expect(wrapper.get("#tally-submit").attributes("disabled")).toBeDefined();
    expect(wrapper.get("#tally-submit").element.parentElement?.getAttribute("title")).toBe("Type the election name to confirm first.");

    await wrapper.get("#tally-confirm").setValue("Board election");
    expect(wrapper.get("#tally-submit").attributes("disabled")).toBeUndefined();
  });

  it("submits to the tally endpoint and reports the tally", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ ok: true, election: { id: 1, status: "tallied" } }), { status: 200 })),
    );

    const wrapper = mount(ElectionTallyAction, {
      props,
    });

    await wrapper.get("button.btn-primary").trigger("click");
    await wrapper.get("#tally-confirm").setValue("Board election");
    await wrapper.get("form").trigger("submit.prevent");
    await flushPromises();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch).toHaveBeenCalledWith(
      "/api/v1/elections/1/tally",
      expect.objectContaining({ method: "POST" }),
    );
    expect(wrapper.emitted("tallied")).toHaveLength(1);
    expect(wrapper.find("#tally-election-modal").exists()).toBe(false);
  });

  it("renders generic errors when the tally request fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ ok: false, error: "Only closed elections can be tallied." }), { status: 400 })),
    );

    const wrapper = mount(ElectionTallyAction, {
      props,
    });

    await wrapper.get("button.btn-primary").trigger("click");
    await wrapper.get("#tally-confirm").setValue("Board election");
    await wrapper.get("form").trigger("submit.prevent");
    await flushPromises();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(wrapper.text()).toContain("Only closed elections can be tallied.");
  });
});
