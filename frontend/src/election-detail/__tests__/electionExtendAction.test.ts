import { mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import ElectionExtendAction from "../ElectionExtendAction.vue";

const props = {
  electionName: "Board election",
  endDatetime: "2026-04-10T10:00:00+00:00",
  viewerTimezone: "UTC",
  apiUrl: "/api/v1/elections/1/extend-end",
};

function flushPromises(): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, 0);
  });
}

describe("ElectionExtendAction", () => {
  afterEach(() => {
    document.cookie = "";
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("opens the modal and requires a matching election name before submit", async () => {
    const wrapper = mount(ElectionExtendAction, { props });

    await wrapper.get("button.btn-warning").trigger("click");

    expect(wrapper.text()).toContain("Type the election name to confirm");
    const submit = wrapper.get("#extend-submit");
    expect(submit.attributes("disabled")).toBeDefined();

    expect(submit.element.parentElement?.getAttribute("title")).toBe("Type the election name to confirm first.");

    await wrapper.get("#extend-confirm").setValue("wrong name");
    expect(wrapper.get("#extend-submit").attributes("disabled")).toBeDefined();

    await wrapper.get("#extend-confirm").setValue("Board election");
    expect(wrapper.get("#extend-submit").attributes("disabled")).toBeUndefined();
    expect(submit.element.parentElement?.getAttribute("title")).toBe("Extend the election end date");

    await wrapper.get("#extend-end-datetime").setValue("");
    expect(submit.attributes("disabled")).toBeDefined();
    expect(submit.element.parentElement?.getAttribute("title")).toBe("Choose the new end date and time first.");
  });

  it("keeps submit disabled for a name the server would reject", async () => {
    const wrapper = mount(ElectionExtendAction, { props: { ...props, electionName: "Élection" } });

    await wrapper.get("button.btn-warning").trigger("click");
    // Decomposed "E" + combining acute: equal to the name under localeCompare, not under the server's casefold.
    await wrapper.get("#extend-confirm").setValue("Élection");

    expect(wrapper.get("#extend-submit").attributes("disabled")).toBeDefined();
  });

  // The server reads the datetime-local value in the viewer's timezone, which the API names.
  it("starts from the current end in the viewer's timezone", async () => {
    const wrapper = mount(ElectionExtendAction, { props: { ...props, viewerTimezone: "Europe/Paris" } });

    await wrapper.get("button.btn-warning").trigger("click");

    const input = wrapper.get<HTMLInputElement>("#extend-end-datetime");
    expect(input.element.value).toBe("2026-04-10T12:00");
    expect(input.attributes("min")).toBe("2026-04-10T12:00");
    expect(wrapper.text()).toContain("Current end: 2026-04-10 12:00 Europe/Paris");
  });

  it("matches the legacy extend modal body spacing", async () => {
    const wrapper = mount(ElectionExtendAction, { props });

    await wrapper.get("button.btn-warning").trigger("click");

    expect(wrapper.get("#extend-end-datetime").element.parentElement?.classList.contains("mb-0")).toBe(true);
    expect(wrapper.get("label[for='extend-end-datetime']").text()).toContain("Required");
  });

  it("renders API errors when the extend request fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ ok: false, error: "Invalid end datetime." }), { status: 400 })),
    );

    const wrapper = mount(ElectionExtendAction, { props });

    await wrapper.get("button.btn-warning").trigger("click");
    await wrapper.get("#extend-confirm").setValue("Board election");
    await wrapper.get("#extend-end-datetime").setValue("2026-04-09T10:00");
    await wrapper.get("form").trigger("submit.prevent");
    await flushPromises();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(wrapper.text()).toContain("Invalid end datetime.");
  });

  it("closes the modal and reports the extension instead of reloading the page", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(
        JSON.stringify({ ok: true, election: { id: 1, end_datetime: "2026-04-12T10:00:00+00:00" } }),
        { status: 200 },
      )),
    );

    const wrapper = mount(ElectionExtendAction, { props });

    await wrapper.get("button.btn-warning").trigger("click");
    await wrapper.get("#extend-confirm").setValue("Board election");
    await wrapper.get("#extend-end-datetime").setValue("2026-04-12T10:00");
    await wrapper.get("form").trigger("submit.prevent");
    await flushPromises();

    expect(wrapper.emitted("extended")).toHaveLength(1);
    expect(wrapper.find("#extend-election-modal").exists()).toBe(false);
  });
});
