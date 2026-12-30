import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent, ref } from "vue";

import LeaveDialog from "../components/LeaveDialog.vue";
import { useUnsavedChanges } from "../composables/useUnsavedChanges";
import { postJson } from "../http";
import { navigate } from "../leaving";

const Page = defineComponent({
  components: { LeaveDialog },
  setup() {
    const form = ref<HTMLFormElement | null>(null);
    return { form, guard: useUnsavedChanges(form, { name: () => "mirror-newsletter" }) };
  },
  template: `
    <div>
      <form ref="form" @submit.prevent>
        <input name="subject" value="Hello">
        <a id="away" href="/users/"><span>Users</span></a>
        <a id="tab" href="/users/" target="_blank">New tab</a>
        <a id="file" href="/invoice.pdf" download>Invoice</a>
        <a id="anchor" href="#subject">Down</a>
        <a id="mail" href="mailto:a@example.org">Mail</a>
      </form>
      <form id="logout" method="post" action="/logout/"><button>Logout</button></form>
      <LeaveDialog :guard="guard" />
    </div>`,
});

const assign = vi.fn();

async function mountPage() {
  const wrapper = mount(Page, { attachTo: document.body });
  await wrapper.vm.guard.markSaved();
  return wrapper;
}

type Page = Awaited<ReturnType<typeof mountPage>>;

async function type(wrapper: Page, value: string): Promise<void> {
  await wrapper.get('input[name="subject"]').setValue(value);
  await flushPromises();
}

/** Whether a plain click on the link was held back. */
function held(wrapper: Page, selector: string, init: MouseEventInit = {}): boolean {
  const click = new MouseEvent("click", { bubbles: true, cancelable: true, button: 0, ...init });
  wrapper.get(selector).element.dispatchEvent(click);
  return click.defaultPrevented;
}

/** Whether the browser would be asked to ask. */
function unloadHeld(): boolean {
  const unload = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(unload);
  return unload.defaultPrevented;
}

describe("leaving with unsaved changes", () => {
  let wrapper: Page;
  // jsdom follows no links: stop it trying, after the page has had its say.
  const stop = (event: Event) => event.preventDefault();

  beforeEach(() => {
    vi.stubGlobal("location", { ...window.location, assign });
  });

  afterEach(() => {
    document.body.innerHTML = "";
    assign.mockReset();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("asks on a link, naming what would be lost, and leaves only when told to", async () => {
    wrapper = await mountPage();
    await type(wrapper, "Changed");

    expect(held(wrapper, "#away span")).toBe(true);
    await flushPromises();
    const dialog = wrapper.get('[role="dialog"]');
    expect(dialog.text()).toContain("Leave without saving?");
    expect(dialog.text()).toContain("Your changes to mirror-newsletter will be lost.");
    expect(document.activeElement?.textContent?.trim()).toBe("Keep editing");

    await dialog.findAll("button").find((button) => button.text() === "Keep editing")!.trigger("click");
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false);
    expect(assign).not.toHaveBeenCalled();

    held(wrapper, "#away");
    await flushPromises();
    await wrapper.findAll("button").find((button) => button.text() === "Leave without saving")!.trigger("click");
    expect(assign).toHaveBeenCalledExactlyOnceWith(expect.stringMatching(/\/users\/$/));
    // Already answered: the browser is not asked again.
    expect(unloadHeld()).toBe(false);
  });

  it("stays quiet when nothing differs: untouched, taken back, or saved", async () => {
    wrapper = await mountPage();
    wrapper.element.addEventListener("click", stop);
    const asked = async () => {
      held(wrapper!, "#away");
      await flushPromises();
      return wrapper!.find('[role="dialog"]').exists() || unloadHeld();
    };

    expect(await asked()).toBe(false);
    await type(wrapper, "Changed");
    await type(wrapper, "Hello");
    expect(await asked()).toBe(false);
    await type(wrapper, "Changed");
    expect(unloadHeld()).toBe(true);
    await wrapper.vm.guard.markSaved();
    expect(await asked()).toBe(false);
  });

  it.each(["#tab", "#file", "#anchor", "#mail"])("does not ask for %s, which keeps the page", async (selector) => {
    wrapper = await mountPage();
    await type(wrapper, "Changed");

    held(wrapper, selector);
    await flushPromises();

    expect(wrapper.find('[role="dialog"]').exists()).toBe(false);
  });

  it("leaves a click that opens a new tab to the browser", async () => {
    wrapper = await mountPage();
    await type(wrapper, "Changed");

    expect(held(wrapper, "#away", { ctrlKey: true })).toBe(false);
    expect(held(wrapper, "#away", { button: 1 })).toBe(false);
  });

  it("asks before the search moves on and before logging out", async () => {
    wrapper = await mountPage();
    await type(wrapper, "Changed");

    navigate("/group/infra/");
    await flushPromises();
    expect(assign).not.toHaveBeenCalled();
    expect(wrapper.find('[role="dialog"]').exists()).toBe(true);
    await wrapper.findAll("button").find((button) => button.text() === "Keep editing")!.trigger("click");

    const submit = vi.spyOn(HTMLFormElement.prototype, "submit").mockImplementation(() => {});
    await wrapper.get("#logout").trigger("submit");
    expect(submit).not.toHaveBeenCalled();
    await wrapper.findAll("button").find((button) => button.text() === "Leave without saving")!.trigger("click");
    expect(submit).toHaveBeenCalledOnce();
  });

  it("does not ask when an expired session sends the page to the login", async () => {
    wrapper = await mountPage();
    await type(wrapper, "Changed");
    vi.stubGlobal("fetch", vi.fn(async () =>
      new Response(JSON.stringify({ ok: false, error: "Authentication required." }), { status: 403 })));

    await postJson("/api/v1/anything", {});

    expect(assign).toHaveBeenCalled();
    expect(unloadHeld()).toBe(false);
  });
});
