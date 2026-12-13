import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import VueModal from "../VueModal.vue";

function pressEscape(): void {
  window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
}

describe("VueModal", () => {
  it("closes on Escape, a backdrop click and the close button, but not a click inside the dialog", async () => {
    const wrapper = mount(VueModal, { props: { title: "Title" }, slots: { default: "<p>Body</p>" } });

    await wrapper.get(".modal-body").trigger("click");
    expect(wrapper.emitted("close")).toBeUndefined();

    pressEscape();
    await wrapper.get(".modal").trigger("click");
    await wrapper.get(".btn-close").trigger("click");

    expect(wrapper.emitted("close")).toHaveLength(3);
  });

  it("cannot be dismissed when dismissible is off", async () => {
    const wrapper = mount(VueModal, { props: { title: "Title", dismissible: false } });

    pressEscape();
    await wrapper.get(".modal").trigger("click");

    expect(wrapper.find(".btn-close").exists()).toBe(false);
    expect(wrapper.emitted("close")).toBeUndefined();
  });

  it("only closes through its close button with a static backdrop", async () => {
    const wrapper = mount(VueModal, { props: { title: "Title", staticBackdrop: true } });

    pressEscape();
    await wrapper.get(".modal").trigger("click");
    expect(wrapper.emitted("close")).toBeUndefined();

    await wrapper.get(".btn-close").trigger("click");
    expect(wrapper.emitted("close")).toHaveLength(1);
  });

  it("stops listening for Escape once unmounted", () => {
    const wrapper = mount(VueModal, { props: { title: "Title" } });
    const emitted = wrapper.emitted();
    wrapper.unmount();

    pressEscape();

    expect(emitted.close).toBeUndefined();
  });

  it("submits its fields as a form when asked to", async () => {
    const wrapper = mount(VueModal, {
      props: { title: "Title", form: true },
      slots: { default: '<input name="confirm">', footer: '<button type="submit">Go</button>' },
    });

    await wrapper.get("form.modal-content").trigger("submit");

    expect(wrapper.emitted("submit")).toHaveLength(1);
  });
});
