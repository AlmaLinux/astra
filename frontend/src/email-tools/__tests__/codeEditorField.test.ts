import { EditorView } from "@codemirror/view";
import { mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import CodeEditorField from "../CodeEditorField.vue";

describe("CodeEditorField", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("posts the current content even before the editor has loaded, and follows the editor once it has", async () => {
    const wrapper = mount(CodeEditorField, {
      props: { modelValue: "<p>Hi</p>", id: "id_html_content", label: "HTML content", name: "html_content", language: "html" },
      attachTo: document.body,
    });

    // The editor is a separate chunk: at first there is only the hidden input.
    expect(wrapper.find(".cm-editor").exists()).toBe(false);
    expect(wrapper.get<HTMLInputElement>('input[type="hidden"][name="html_content"]').element.value).toBe("<p>Hi</p>");

    // Loading the editor chunk takes longer than waitFor's default second when the whole suite runs at once.
    await vi.waitFor(() => expect(wrapper.find(".cm-editor").exists()).toBe(true), { timeout: 10_000 });
    EditorView.findFromDOM(wrapper.get(".cm-editor").element as HTMLElement)!.dispatch({ changes: { from: 0, insert: "<b>x</b>" } });

    expect(wrapper.emitted("update:modelValue")?.at(-1)).toEqual(["<b>x</b><p>Hi</p>"]);
    await wrapper.setProps({ modelValue: "<b>x</b><p>Hi</p>" });
    expect(wrapper.get<HTMLInputElement>('input[type="hidden"]').element.value).toBe("<b>x</b><p>Hi</p>");
    wrapper.unmount();
  });
});
