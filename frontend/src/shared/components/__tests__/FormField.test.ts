import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { afterEach, describe, expect, it } from "vitest";
import { defineComponent, h } from "vue";

import { useFormValidation } from "../../composables/useFormValidation";
import FormField from "../FormField.vue";
import ListEditor from "../ListEditor.vue";

const serverField = { id: "id_name", required: true, errors: ["This field is required."] };

describe("FormField", () => {
  it("labels the control from a server field, marks it required and lists its errors", () => {
    const wrapper = mount(FormField, {
      props: { label: "Name", field: serverField, helpText: "Shown publicly." },
      slots: { default: '<input id="id_name">' },
    });

    expect(wrapper.get("label").attributes("for")).toBe("id_name");
    expect(wrapper.get("label .visually-hidden").text()).toBe("Required");
    expect(wrapper.get(".form-text").text()).toBe("Shown publicly.");
    expect(wrapper.get(".invalid-feedback").text()).toBe("This field is required.");
  });

  it("lets explicit props win over the server field", () => {
    const wrapper = mount(FormField, {
      props: { label: "Name", field: serverField, inputId: "other", required: false, errors: [] },
      slots: { default: '<input id="other">' },
    });

    expect(wrapper.get("label").attributes("for")).toBe("other");
    expect(wrapper.find(".form-required-indicator").exists()).toBe(false);
    expect(wrapper.find(".invalid-feedback").exists()).toBe(false);
  });

  it("puts a checkbox before its label", () => {
    const wrapper = mount(FormField, {
      props: { label: "I agree", inputId: "id_agree", required: true, check: true },
      slots: { default: '<input id="id_agree" type="checkbox" class="form-check-input">' },
    });

    expect(wrapper.classes()).toContain("form-check");
    expect(wrapper.element.firstElementChild?.id).toBe("id_agree");
    expect(wrapper.get("label").classes()).toContain("form-check-label");
  });
});

describe("FormField accessibility of a field with an error", () => {
  const wrappers: VueWrapper[] = [];
  afterEach(() => {
    wrappers.splice(0).forEach((wrapper) => wrapper.unmount());
  });

  /** The text a screen reader reads as the control's description. */
  function description(wrapper: VueWrapper, control: Element): string[] {
    const ids = (control.getAttribute("aria-describedby") ?? "").split(" ").filter(Boolean);
    return ids.map((id) => wrapper.element.querySelector(`#${id}`)?.textContent?.trim() ?? `missing ${id}`);
  }

  async function mountField(props: Record<string, unknown>, slot: string): Promise<VueWrapper> {
    const wrapper = mount(FormField, { props: { label: "Name", ...props }, slots: { default: slot }, attachTo: document.body });
    wrappers.push(wrapper);
    await flushPromises();
    return wrapper;
  }

  it.each([
    ["with help text", "Shown publicly.", ["Shown publicly.", "Too short."]],
    ["without help text", undefined, ["Too short."]],
  ])("is marked invalid and described by its message, %s", async (_name, helpText, expected) => {
    const wrapper = await mountField(
      { inputId: "id_name", errors: ["Too short."], helpText },
      '<input id="id_name" class="form-control is-invalid">',
    );
    const input = wrapper.get("input").element;

    expect(input.getAttribute("aria-invalid")).toBe("true");
    expect(description(wrapper, input)).toEqual(expected);

    await wrapper.setProps({ errors: [] });
    wrapper.get("input").element.classList.remove("is-invalid");
    await flushPromises();
    expect(input.hasAttribute("aria-invalid")).toBe(false);
    expect(input.hasAttribute("aria-describedby")).toBe(false);
  });

  it("follows errors that arrive later, keeping the control's own description", async () => {
    const wrapper = await mountField(
      { inputId: "id_name", errors: [] },
      '<input id="id_name" aria-describedby="elsewhere" class="form-control">',
    );
    const input = wrapper.get("input").element;
    expect(input.hasAttribute("aria-invalid")).toBe(false);

    await wrapper.setProps({ errors: ["Taken."] });
    await flushPromises();
    expect(input.getAttribute("aria-invalid")).toBe("true");
    expect(input.getAttribute("aria-describedby")?.split(" ")[0]).toBe("elsewhere");

    await wrapper.setProps({ errors: [] });
    await flushPromises();
    expect(input.getAttribute("aria-describedby")).toBe("elsewhere");
  });

  it("covers a checkbox and a control inside an input group", async () => {
    const checkbox = await mountField(
      { inputId: "id_agree", check: true, errors: ["Required."] },
      '<input id="id_agree" type="checkbox" class="form-check-input is-invalid">',
    );
    const group = await mountField(
      { inputId: "id_amount", errors: ["Too high."] },
      '<div class="input-group"><span class="input-group-text">$</span><input id="id_amount" class="form-control is-invalid"></div>',
    );

    for (const [wrapper, message] of [[checkbox, "Required."], [group, "Too high."]] as const) {
      const input = wrapper.get("input").element;
      expect(input.getAttribute("aria-invalid")).toBe("true");
      expect(description(wrapper, input)).toEqual([message]);
    }
  });

  it("marks every refused row of a list", async () => {
    const wrapper = mount(FormField, {
      props: { label: "Website", inputId: "id_web", errors: ["Enter a valid URL."] },
      slots: {
        default: () => h(ListEditor, { modelValue: "a\nb", label: "Website", addLabel: "Add", inputId: "id_web", invalid: true }),
      },
      attachTo: document.body,
    });
    wrappers.push(wrapper);
    await flushPromises();

    for (const input of wrapper.findAll("tbody input")) {
      expect(input.element.getAttribute("aria-invalid")).toBe("true");
      expect(description(wrapper, input.element)).toEqual(["Enter a valid URL."]);
    }
  });

  it("covers the browser's own refusals and a message the page puts beside the control", async () => {
    const Page = defineComponent({
      setup() {
        const { validateForm, onFieldInput } = useFormValidation();
        return () =>
          h("form", { onSubmit: (event: Event) => { event.preventDefault(); validateForm(event.target as HTMLFormElement); }, onInput: onFieldInput }, [
            h(FormField, { label: "Name", inputId: "id_name" }, {
              default: () => [
                h("input", { id: "id_name", class: "form-control", required: true }),
                h("div", { class: "invalid-feedback" }, "Does not match."),
              ],
            }),
          ]);
      },
    });
    const wrapper = mount(Page, { attachTo: document.body });
    wrappers.push(wrapper);
    const input = wrapper.get("input");
    await flushPromises();
    expect(input.element.hasAttribute("aria-invalid")).toBe(false);
    expect(input.element.hasAttribute("aria-describedby")).toBe(false);

    await wrapper.trigger("submit");
    await flushPromises();
    expect(input.element.getAttribute("aria-invalid")).toBe("true");
    expect(description(wrapper, input.element)).toEqual(["Does not match."]);

    await input.setValue("Ada");
    await flushPromises();
    expect(input.element.hasAttribute("aria-invalid")).toBe(false);
    expect(input.element.hasAttribute("aria-describedby")).toBe(false);
  });
});
