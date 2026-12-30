import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import RemoteSelect from "../RemoteSelect.vue";

type Select2Options = { ajax: { data: (params?: { term?: string }) => Record<string, string> } };
type Select2Handler = (event: { params?: { data?: { id: string; text: string } } }) => void;

/** Stands in for the jQuery select2 base.html loads: keeps what the component hands it. */
function stubSelect2() {
  const handlers = new Map<string, Select2Handler>();
  const select2 = vi.fn();
  const element = { select2, on: (event: string, handler: Select2Handler) => handlers.set(event, handler), trigger: vi.fn() };
  vi.stubGlobal("jQuery", Object.assign(() => element, { fn: { select2: vi.fn() } }));
  return { handlers, options: () => select2.mock.calls[0][0] as Select2Options };
}

const props = { name: "username", value: "", label: "", ajaxUrl: "/search/", toChoices: () => [] };

describe("RemoteSelect", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("keeps one control on view when it has an error, which the visible one says", async () => {
    // What select2 does to the page: hide the select and put its own control after it.
    const element = (select: Element) => ({
      select2: () => {
        select.classList.add("select2-hidden-accessible");
        select.insertAdjacentHTML("afterend", '<span><span class="select2-selection" aria-describedby="own"></span></span>');
      },
      on: () => {},
      trigger: () => {},
    });
    vi.stubGlobal("jQuery", Object.assign(element, { fn: { select2: vi.fn() } }));
    const wrapper = mount(RemoteSelect, { props, attachTo: document.body });
    const select = wrapper.get("select").element;
    const visible = document.querySelector(".select2-selection")!;

    await wrapper.setProps({ invalid: true });
    select.setAttribute("aria-invalid", "true");
    select.setAttribute("aria-describedby", "why");
    await flushPromises();

    expect([...select.classList]).toEqual(["form-select", "select2-hidden-accessible", "is-invalid"]);
    expect(visible.getAttribute("aria-invalid")).toBe("true");
    expect(visible.getAttribute("aria-describedby")).toBe("own why");

    await wrapper.setProps({ invalid: false });
    select.removeAttribute("aria-invalid");
    select.removeAttribute("aria-describedby");
    await flushPromises();

    expect([...select.classList]).toEqual(["form-select", "select2-hidden-accessible"]);
    expect(visible.hasAttribute("aria-invalid")).toBe(false);
    expect(visible.getAttribute("aria-describedby")).toBe("own");
  });

  it("names the control it shows after the field's label as well as what is picked", async () => {
    const element = (select: Element) => ({
      select2: () => {
        select.classList.add("select2-hidden-accessible");
        select.insertAdjacentHTML("afterend", '<span><span class="select2-selection" aria-labelledby="picked"></span></span>');
      },
      on: () => {},
      trigger: () => {},
    });
    vi.stubGlobal("jQuery", Object.assign(element, { fn: { select2: vi.fn() } }));
    document.body.innerHTML = '<label for="representative">Representative</label><div></div>';

    mount(RemoteSelect, { props: { ...props, id: "representative" }, attachTo: "div" });
    await flushPromises();

    const label = document.querySelector("label")!;
    expect(label.id).not.toBe("");
    expect(document.querySelector(".select2-selection")!.getAttribute("aria-labelledby")).toBe(`${label.id} picked`);
    document.body.innerHTML = "";
  });

  it("shows why an option can't be picked under its name", () => {
    const { options } = stubSelect2();
    mount(RemoteSelect, { props });
    const { templateResult } = options() as unknown as { templateResult: (choice: object) => string | HTMLElement };

    expect(templateResult({ id: "carol", text: "Carol (carol)" })).toBe("Carol (carol)");
    const shown = templateResult({ id: "dan", text: "Dan (dan)", disabled: true, note: "Already <taken>." }) as HTMLElement;
    expect([...shown.children].map((line) => line.textContent)).toEqual(["Dan (dan)", "Already <taken>."]);
  });

  it("searches for what was typed, with the page's own parameters", () => {
    const { options } = stubSelect2();
    mount(RemoteSelect, { props: { ...props, extraParams: () => ({ organization: "7" }) } });

    expect(options().ajax.data({ term: "al" })).toEqual({ q: "al", organization: "7" });
    // Opening the list searches before anything is typed.
    expect(options().ajax.data(undefined)).toEqual({ q: "", organization: "7" });
  });

  it("reports a pick and its removal, but not the value it already has", async () => {
    const { handlers } = stubSelect2();
    const wrapper = mount(RemoteSelect, { props });
    const pick = () => handlers.get("select2:select")!({ params: { data: { id: "alice", text: "Alice" } } });

    pick();
    await wrapper.setProps({ value: "alice" });
    pick();
    handlers.get("select2:clear")!({});

    expect(wrapper.emitted("change")).toEqual([[{ id: "alice", text: "Alice" }], [{ id: "", text: "" }]]);
  });
});
