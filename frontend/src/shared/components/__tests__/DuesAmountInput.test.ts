import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import DuesAmountInput from "../DuesAmountInput.vue";

describe("DuesAmountInput", () => {
  it("drops anything but digits as it is typed", async () => {
    const wrapper = mount(DuesAmountInput, { props: { id: "dues", modelValue: "", defaultUsd: 20000 } });
    const input = wrapper.get<HTMLInputElement>("input");

    await input.setValue("10aa");

    expect(input.element.value).toBe("10");
    expect(wrapper.emitted("update:modelValue")?.at(-1)).toEqual(["10"]);
  });

  it("flags amounts above the standard price", async () => {
    const wrapper = mount(DuesAmountInput, { props: { id: "dues", modelValue: "25000", defaultUsd: 20000 } });

    expect(wrapper.get("input").classes()).toContain("is-invalid");
    expect(wrapper.text()).toContain("The annual dues can't exceed the standard price of $20,000.");

    await wrapper.setProps({ modelValue: "20000" });
    expect(wrapper.get("input").classes()).not.toContain("is-invalid");
  });
});

describe("DuesAmountInput after a refusal", () => {
  it("shows one message at a time, and drops the server's once the amount is edited", async () => {
    const wrapper = mount(DuesAmountInput, {
      props: { id: "dues", modelValue: "25000", defaultUsd: 20000, serverErrors: ["Refused by the server."] },
    });
    const messages = () => wrapper.findAll(".invalid-feedback").map((message) => message.text());

    expect(messages()).toEqual(["The annual dues can't exceed the standard price of $20,000."]);

    await wrapper.setProps({ modelValue: "20000" });
    expect(messages()).toEqual(["Refused by the server."]);

    await wrapper.get("input").setValue("1500");
    expect(messages()).toEqual([]);

    await wrapper.setProps({ modelValue: "1500", serverErrors: ["Refused by the server."] });
    expect(messages()).toEqual(["Refused by the server."]);
  });
});
