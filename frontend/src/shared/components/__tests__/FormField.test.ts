import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import FormField from "../FormField.vue";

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
