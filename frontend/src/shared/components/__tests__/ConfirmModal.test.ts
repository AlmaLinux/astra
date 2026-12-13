import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import ConfirmModal from "../ConfirmModal.vue";

function confirmButton(wrapper: ReturnType<typeof mount>) {
  return wrapper.get("[data-test='confirm']");
}

describe("ConfirmModal", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("posts its action and reports the answer", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ ok: true, id: 7 })));
    vi.stubGlobal("fetch", fetchMock);
    const body = new FormData();
    body.append("key", "logo.png");

    const wrapper = mount(ConfirmModal, {
      props: { title: "Delete?", confirmLabel: "Delete", confirmTestId: "confirm", actionUrl: "/api/v1/thing/delete", actionBody: body },
    });
    await confirmButton(wrapper).trigger("click");
    expect(confirmButton(wrapper).attributes("disabled")).toBeDefined();
    await flushPromises();

    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/thing/delete");
    expect(init.method).toBe("POST");
    expect((init.body as FormData).get("key")).toBe("logo.png");
    expect(wrapper.emitted("done")).toEqual([[{ ok: true, id: 7 }]]);
    expect(wrapper.emitted("confirm")).toBeUndefined();
  });

  it("keeps itself open with the error inside when the action fails", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ok: false, error: "Template is in use." }), { status: 400 })));

    const wrapper = mount(ConfirmModal, {
      props: { title: "Delete?", confirmLabel: "Delete", confirmTestId: "confirm", actionUrl: "/api/v1/thing/delete" },
    });
    await confirmButton(wrapper).trigger("click");
    await flushPromises();

    expect(wrapper.get(".alert-danger").text()).toBe("Template is in use.");
    expect(confirmButton(wrapper).attributes("disabled")).toBeUndefined();
    expect(wrapper.emitted("done")).toBeUndefined();
    expect(wrapper.emitted("close")).toBeUndefined();
  });
});
