import { diagnosticCount, forceLinting } from "@codemirror/lint";
import { EditorView } from "@codemirror/view";
import { mount } from "@vue/test-utils";
import { afterEach, describe, expect, it } from "vitest";
import { nextTick } from "vue";

import CodeEditor from "../CodeEditor.vue";

function mountEditor(props: Partial<InstanceType<typeof CodeEditor>["$props"]> = {}) {
  return mount(CodeEditor, {
    props: { modelValue: "<p>Hi</p>", id: "id_html_content", label: "HTML content", name: "html_content", language: "html", ...props },
    attachTo: document.body,
  });
}

function view(wrapper: ReturnType<typeof mountEditor>): EditorView {
  return EditorView.findFromDOM(wrapper.element as HTMLElement)!;
}

describe("CodeEditor", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("is named for assistive technology and posts its content with the form", () => {
    const wrapper = mountEditor();

    expect(wrapper.get(".cm-content").attributes("aria-label")).toBe("HTML content");
    expect(wrapper.get<HTMLInputElement>('input[type="hidden"][name="html_content"]').element.value).toBe("<p>Hi</p>");
    wrapper.unmount();
  });

  it("emits what the operator types and follows outside changes", async () => {
    const wrapper = mountEditor();

    view(wrapper).dispatch({ changes: { from: 0, to: 0, insert: "<h1>x</h1>" } });
    expect(wrapper.emitted("update:modelValue")?.at(-1)).toEqual(["<h1>x</h1><p>Hi</p>"]);

    await wrapper.setProps({ modelValue: "Replaced" });
    expect(view(wrapper).state.doc.toString()).toBe("Replaced");
    expect(wrapper.get<HTMLInputElement>('input[type="hidden"]').element.value).toBe("Replaced");
    // Following an outside change is not an edit.
    expect(wrapper.emitted("update:modelValue")).toHaveLength(1);
    wrapper.unmount();
  });

  it("highlights Django variables, tags and comments", async () => {
    const wrapper = mountEditor({ modelValue: "<p>{% if name %}Hi {{ name }}{# note #}</p>" });
    await nextTick();

    expect(wrapper.get(".cm-django-tag").text()).toBe("{% if name %}");
    expect(wrapper.get(".cm-mustache").text()).toBe("{{ name }}");
    expect(wrapper.get(".cm-django-comment").text()).toBe("{# note #}");
    wrapper.unmount();
  });

  it("lints HTML but leaves plain text alone", async () => {
    const html = mountEditor({ modelValue: "<div><p>Unclosed" });
    forceLinting(view(html));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(diagnosticCount(view(html).state)).toBeGreaterThan(0);
    html.unmount();

    const text = mountEditor({ modelValue: "<div><p>Unclosed", language: "text", name: "text_content" });
    expect(text.find(".cm-gutters").exists()).toBe(false);
    text.unmount();
  });

  it("cannot be edited while disabled", () => {
    const wrapper = mountEditor({ disabled: true });

    expect(wrapper.get(".cm-content").attributes("contenteditable")).toBe("false");
    wrapper.unmount();
  });
});
