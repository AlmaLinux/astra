import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import ElectionExtendAction from "../ElectionExtendAction.vue";

const props = {
  electionName: "Board election",
  endDatetime: "2026-04-10T10:00:00+00:00",
  viewerTimezone: "UTC",
  apiUrl: "/api/v1/elections/1/extend-end",
};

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

  it("says when voting ends now, and that no email goes out", async () => {
    const wrapper = mount(ElectionExtendAction, { props });

    await wrapper.get("button.btn-warning").trigger("click");

    expect(wrapper.get(".modal-title").text()).toBe("Extend election");
    expect(wrapper.get(".modal b").element.parentElement?.textContent?.trim()).toBe("Voting now ends on Apr 10, 2026, 10:00 (UTC).");
    expect(wrapper.text()).toContain("No email goes out to voters. Their invitation still shows the old end.");
    expect(wrapper.get("#extend-submit").text()).toBe("Extend election");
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
    expect(wrapper.text()).toContain("Voting now ends on Apr 10, 2026, 12:00 (Europe/Paris).");
  });

  // The server may name a zone this browser's Intl does not have.
  it("shows the end in UTC, and says so, when the browser does not know the viewer's timezone", async () => {
    const wrapper = mount(ElectionExtendAction, { props: { ...props, viewerTimezone: "Nowhere/Unknown" } });

    await wrapper.get("button.btn-warning").trigger("click");

    expect(wrapper.get<HTMLInputElement>("#extend-end-datetime").element.value).toBe("2026-04-10T10:00");
    expect(wrapper.text()).toContain("Voting now ends on Apr 10, 2026, 10:00 (UTC).");
  });

  it("forgets a typed end date when the dialog is cancelled", async () => {
    const wrapper = mount(ElectionExtendAction, { props });
    await wrapper.get("button.btn-warning").trigger("click");
    await wrapper.get("#extend-end-datetime").setValue("2026-05-01T10:00");

    await wrapper.get(".modal-footer button.btn-outline-secondary").trigger("click");
    expect(wrapper.find("#extend-election-modal").exists()).toBe(false);
    await wrapper.get("button.btn-warning").trigger("click");

    expect(wrapper.get<HTMLInputElement>("#extend-end-datetime").element.value).toBe("2026-04-10T10:00");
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

    expect(JSON.parse(String(vi.mocked(fetch).mock.calls[0][1]?.body))).toEqual({
      confirm: "Board election",
      end_datetime: "2026-04-12T10:00",
    });
    expect(wrapper.emitted("extended")).toHaveLength(1);
    expect(wrapper.find("#extend-election-modal").exists()).toBe(false);
  });
});
