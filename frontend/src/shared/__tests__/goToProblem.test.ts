import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";
import { defineComponent, reactive, ref } from "vue";

import FormField from "../components/FormField.vue";
import FormProblemLine from "../components/FormProblemLine.vue";
import { useFormValidation } from "../composables/useFormValidation";

/** A form whose fields sit in a closed tab, a collapsed part and behind a Select2 control. */
const Page = defineComponent({
  components: { FormField, FormProblemLine },
  setup() {
    const tab = ref("a");
    const open = ref(false);
    const errors = reactive<Record<string, string[]>>({ logo: [], note: [], who: [] });
    const form = ref<HTMLFormElement | null>(null);
    return { tab, open, errors, form, ...useFormValidation() };
  },
  template: `
    <form ref="form" novalidate @focusout="onFieldBlur" @input="onFieldInput" @change="onFieldInput">
      <div class="alert alert-danger">Refused.</div>
      <button type="button" aria-controls="pane-b" @click="tab = 'b'">B</button>
      <button type="button" aria-controls="part" @click="open = !open">More</button>
      <div id="pane-b" class="tab-pane" :class="{ active: tab === 'b' }">
        <div id="part" class="collapse" :class="{ show: open }">
          <FormField label="Accounts logo" input-id="logo" :errors="errors.logo">
            <input id="logo" name="logo" type="file" accept="image/*" :class="{ 'is-invalid': errors.logo.length }">
          </FormField>
        </div>
      </div>
      <FormField label="Who" input-id="who" :errors="errors.who">
        <select id="who" class="select2-hidden-accessible"></select><span class="select2-container"><span class="select2-selection" tabindex="0"></span></span>
      </FormField>
      <FormField label="Name" input-id="name" required><input id="name" name="name" required></FormField>
      <FormProblemLine :problem="problem" prefix="Not created yet" />
    </form>`,
});

function mountPage() {
  return mount(Page, { attachTo: document.body });
}

function line(wrapper: ReturnType<typeof mountPage>): string {
  return wrapper.get('[role="status"]').text().replace(/\s+/g, " ");
}

describe("going to the problem", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
  });

  it("opens the closed tab and part, focuses the file field and names it beside the button", async () => {
    const wrapper = mountPage();
    wrapper.vm.errors.logo = ["Upload a valid image."];

    await wrapper.vm.showRefusal(wrapper.vm.form!);
    await flushPromises();

    expect(wrapper.vm.tab).toBe("b");
    expect(wrapper.vm.open).toBe(true);
    expect(document.activeElement?.id).toBe("logo");
    expect(line(wrapper)).toBe("Not created yet: Accounts logo needs a valid image.");
  });

  it("does not call a valid image that is too large invalid", async () => {
    const wrapper = mountPage();
    wrapper.vm.errors.logo = ["Image is too large (maximum 5120 KB)."];

    await wrapper.vm.showRefusal(wrapper.vm.form!);
    await flushPromises();

    expect(line(wrapper)).toBe("Not created yet: Accounts logo: Image is too large (maximum 5120 KB).");
  });

  it("focuses the control Select2 shows, and says how many more problems there are", async () => {
    const wrapper = mountPage();
    wrapper.vm.errors.who = ["That user is already the representative of another organization."];
    await flushPromises();

    expect(wrapper.vm.validateForm(wrapper.vm.form!)).toBe(false);
    await flushPromises();

    expect(document.activeElement?.className).toBe("select2-selection");
    expect(line(wrapper)).toBe(
      "Not created yet: Who: That user is already the representative of another organization. 1 more problem to fix.",
    );
  });

  it("follows the link to the field, and moves on as problems are fixed", async () => {
    const wrapper = mountPage();
    wrapper.vm.validateForm(wrapper.vm.form!);
    await flushPromises();
    expect(line(wrapper)).toBe("Not created yet: Name is required.");

    (document.activeElement as HTMLElement).blur();
    await wrapper.get('[role="status"] a').trigger("click");
    expect(document.activeElement?.id).toBe("name");

    await wrapper.get("#name").setValue("Acme");
    expect(line(wrapper)).toBe("");
  });

  it("scrolls the page's alert into view when no field can show the problem", async () => {
    const wrapper = mountPage();
    const scrollIntoView = vi.fn();
    (wrapper.get(".alert").element as HTMLElement).scrollIntoView = scrollIntoView;

    await wrapper.vm.showRefusal(wrapper.vm.form!);

    expect(scrollIntoView).toHaveBeenCalled();
    expect(line(wrapper)).toBe("");
  });
});
