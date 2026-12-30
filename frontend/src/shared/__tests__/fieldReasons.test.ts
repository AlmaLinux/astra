import { mount } from "@vue/test-utils";
import { afterEach, describe, expect, it } from "vitest";
import { defineComponent, ref } from "vue";

import FormField from "../components/FormField.vue";
import { useFormValidation } from "../composables/useFormValidation";

/** A form with a server-refusable URL field, an email field and a field with its own rule. */
const Page = defineComponent({
  components: { FormField },
  setup() {
    const errors = ref<string[]>([]);
    const validation = useFormValidation(() => {
      const domain = document.querySelector<HTMLInputElement>("#domain");
      domain?.setCustomValidity(domain.value && !domain.value.includes(".") ? "Enter a valid domain name." : "");
    });
    return { errors, ...validation };
  },
  template: `
    <form novalidate @focusout="onFieldBlur" @input="onFieldInput" @change="onFieldInput">
      <FormField label="URL" input-id="url" :errors="errors">
        <input id="url" name="url" type="url" :class="{ 'is-invalid': errors.length }">
      </FormField>
      <FormField label="Mailing list" input-id="list"><input id="list" name="list" type="email"></FormField>
      <FormField label="Domain" input-id="domain"><input id="domain" name="domain"></FormField>
      <table><tbody><tr><td><input id="seats" name="seats" required></td></tr></tbody></table>
    </form>`,
});

function mountPage() {
  return mount(Page, { attachTo: document.body });
}

type Page = ReturnType<typeof mountPage>;

async function enter(wrapper: Page, selector: string, value: string): Promise<void> {
  await wrapper.get(selector).setValue(value);
  await wrapper.get(selector).trigger("focusout");
}

/** The messages shown for the field `selector` sits in. */
function reasons(wrapper: Page, selector: string): string[] {
  const field = wrapper.get(selector).element.parentElement!;
  return [...field.querySelectorAll(".invalid-feedback:not(.d-none)")].map((message) => message.textContent!.trim());
}

describe("the reason under a refused field", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("is shown in our words, follows the value and goes when it is fixed", async () => {
    const wrapper = mountPage();

    await enter(wrapper, "#url", "not a url");
    await enter(wrapper, "#list", "nope");
    expect(reasons(wrapper, "#url")).toEqual(["Enter a full address, starting with https://"]);
    expect(reasons(wrapper, "#list")).toEqual(["Enter an email address, for example wiki@lists.almalinux.org"]);
    const url = wrapper.get("#url");
    expect(url.attributes("aria-invalid")).toBe("true");
    const described = url.attributes("aria-describedby")!;
    expect(document.getElementById(described)!.textContent).toContain("starting with https://");

    await url.setValue("https://almalinux.org");
    expect(reasons(wrapper, "#url")).toEqual([]);
    expect(url.attributes("aria-describedby")).toBeUndefined();
  });

  it("replaces the server's message once the field is edited, never showing both", async () => {
    const wrapper = mountPage();
    wrapper.vm.errors = ["URL must be a public address."];
    await wrapper.vm.$nextTick();

    await wrapper.get("#url").trigger("focusout");
    expect(reasons(wrapper, "#url")).toEqual(["URL must be a public address."]);

    await enter(wrapper, "#url", "still wrong");
    expect(reasons(wrapper, "#url")).toEqual(["Enter a full address, starting with https://"]);

    await enter(wrapper, "#url", "https://almalinux.org");
    expect(reasons(wrapper, "#url")).toEqual([]);
  });

  it("keeps a page rule's own words, and names a field outside a FormField too", async () => {
    const wrapper = mountPage();

    await enter(wrapper, "#domain", "nodot");
    expect(reasons(wrapper, "#domain")).toEqual(["Enter a valid domain name."]);

    wrapper.vm.validateForm(wrapper.element as HTMLFormElement);
    const seats = wrapper.get("#seats");
    expect(reasons(wrapper, "#seats")).toHaveLength(1);
    expect(document.getElementById(seats.attributes("aria-describedby")!)!.textContent).toBeTruthy();

    await seats.setValue("3");
    expect(reasons(wrapper, "#seats")).toEqual([]);
    expect(seats.attributes("aria-describedby")).toBeUndefined();
  });
});
