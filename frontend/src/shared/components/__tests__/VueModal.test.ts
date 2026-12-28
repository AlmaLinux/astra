import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import { defineComponent, onMounted, ref } from "vue";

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

  describe("focus", () => {
    const slots = {
      default: '<input id="first-field"><button id="last-button" type="button">Go</button>',
    };

    function mountAttached(extra: { slots?: Record<string, string>; props?: Record<string, unknown> } = {}) {
      return mount(VueModal, { props: { title: "Title", ...extra.props }, slots: extra.slots ?? slots, attachTo: document.body });
    }

    function pressTab(target: Element, shiftKey = false): KeyboardEvent {
      const event = new KeyboardEvent("keydown", { key: "Tab", shiftKey, bubbles: true, cancelable: true });
      target.dispatchEvent(event);
      return event;
    }

    it("moves focus into the dialog on mount, to its first focusable element", () => {
      const wrapper = mountAttached();

      expect(document.activeElement).toBe(wrapper.get(".btn-close").element);
      wrapper.unmount();
    });

    it("leaves focus on a field the caller already focused", () => {
      // Callers autofocus in their own onMounted, which runs before the modal's.
      const Host = defineComponent({
        components: { VueModal },
        setup() {
          const field = ref<HTMLInputElement | null>(null);
          onMounted(() => field.value?.focus());
          return { field };
        },
        template: '<VueModal title="T"><input ref="field"></VueModal>',
      });
      const focusing = mount(Host, { attachTo: document.body });

      expect(document.activeElement).toBe(focusing.get("input").element);
      focusing.unmount();
    });

    it("keeps Tab inside the dialog, wrapping at either end", () => {
      const wrapper = mountAttached();
      const last = wrapper.get("#last-button").element as HTMLElement;
      const first = wrapper.get(".btn-close").element as HTMLElement;

      last.focus();
      expect(pressTab(last).defaultPrevented).toBe(true);
      expect(document.activeElement).toBe(first);

      expect(pressTab(first, true).defaultPrevented).toBe(true);
      expect(document.activeElement).toBe(last);

      // In the middle the browser moves focus itself.
      const middle = wrapper.get("#first-field").element as HTMLElement;
      middle.focus();
      expect(pressTab(middle).defaultPrevented).toBe(false);

      // Every other key is left to the field, at the edges too.
      last.focus();
      const letter = new KeyboardEvent("keydown", { key: "a", bubbles: true, cancelable: true });
      last.dispatchEvent(letter);
      expect(letter.defaultPrevented).toBe(false);
      expect(document.activeElement).toBe(last);
      wrapper.unmount();
    });

    it("gives focus back to the opener when it is removed", () => {
      const opener = document.createElement("button");
      document.body.append(opener);
      opener.focus();
      const wrapper = mountAttached();
      expect(document.activeElement).not.toBe(opener);

      wrapper.unmount();

      expect(document.activeElement).toBe(opener);
      opener.remove();
    });
  });

  it("lets Escape close only the topmost of stacked dialogs", async () => {
    const below = mount(VueModal, { props: { title: "Below" } });
    const above = mount(VueModal, { props: { title: "Above" } });

    pressEscape();
    expect(above.emitted("close")).toHaveLength(1);
    expect(below.emitted("close")).toBeUndefined();

    // Once the top one is gone the one under it answers again.
    above.unmount();
    pressEscape();
    expect(below.emitted("close")).toHaveLength(1);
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
