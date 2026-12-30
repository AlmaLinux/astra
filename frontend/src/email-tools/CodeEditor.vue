<script setup lang="ts">
// A CodeMirror editor for email template sources (v-model). `html` adds HTML syntax highlighting
// and linting; both highlight Django template syntax ({{ variables }}, {% tags %}, {# comments #}).
import { defaultKeymap, history, historyKeymap } from "@codemirror/commands";
import { html } from "@codemirror/lang-html";
import { HighlightStyle, syntaxHighlighting } from "@codemirror/language";
import { linter, lintGutter, type Diagnostic } from "@codemirror/lint";
import { Annotation, Compartment, EditorState } from "@codemirror/state";
import {
  Decoration,
  EditorView,
  keymap,
  MatchDecorator,
  ViewPlugin,
  type DecorationSet,
  type ViewUpdate,
} from "@codemirror/view";
import { tags } from "@lezer/highlight";
import { HTMLHint } from "htmlhint/dist/core/core.js";
import { onBeforeUnmount, onMounted, ref, watch } from "vue";

const props = withDefaults(
  defineProps<{
    modelValue: string;
    id: string;
    // Names the editable element: a <label for> can't reach a contenteditable.
    label: string;
    language: "html" | "text";
    disabled?: boolean;
  }>(),
  { disabled: false },
);

const emit = defineEmits<{ (event: "update:modelValue", value: string): void }>();

// Django tags are matched line by line; an unclosed opener runs to the end of its line.
const DJANGO_SYNTAX = /\{\{.*?(?:\}\}|$)|\{%.*?(?:%\}|$)|\{#.*?(?:#\}|$)/g;
const djangoMatcher = new MatchDecorator({
  regexp: DJANGO_SYNTAX,
  decoration: (match) => Decoration.mark({
    class: match[0].startsWith("{{") ? "cm-mustache" : match[0].startsWith("{%") ? "cm-django-tag" : "cm-django-comment",
  }),
});
const djangoSyntax = ViewPlugin.fromClass(
  class {
    decorations: DecorationSet;

    constructor(view: EditorView) {
      this.decorations = djangoMatcher.createDeco(view);
    }

    update(update: ViewUpdate): void {
      this.decorations = djangoMatcher.updateDeco(update, this.decorations);
    }
  },
  { decorations: (plugin) => plugin.decorations },
);

// Colours are CSS variables that follow data-bs-theme (defined in the style block below).
const highlightStyle = HighlightStyle.define([
  { tag: [tags.tagName, tags.angleBracket], color: "var(--alx-cm-tag)" },
  { tag: tags.attributeName, color: "var(--alx-cm-attribute)" },
  { tag: [tags.string, tags.attributeValue], color: "var(--alx-cm-string)" },
  { tag: [tags.comment, tags.docString], color: "var(--alx-cm-comment)" },
  { tag: [tags.keyword, tags.operator], color: "var(--alx-cm-keyword)" },
  { tag: [tags.number, tags.bool, tags.atom], color: "var(--alx-cm-number)" },
  { tag: [tags.propertyName, tags.definition(tags.propertyName)], color: "var(--alx-cm-property)" },
]);

const HTML_LINT_RULES = {
  "tagname-lowercase": true,
  "attr-lowercase": true,
  "attr-value-double-quotes": true,
  "doctype-first": false,
  "tag-pair": true,
  "spec-char-escape": true,
  "id-unique": true,
  "src-not-empty": true,
  "attr-no-duplication": true,
};

function lintHtml(view: EditorView): Diagnostic[] {
  const doc = view.state.doc;
  return HTMLHint.verify(doc.toString(), HTML_LINT_RULES).map((hint) => {
    const line = doc.line(Math.min(Math.max(hint.line, 1), doc.lines));
    const from = Math.min(line.from + Math.max(hint.col - 1, 0), line.to);
    return { from, to: Math.min(from + 1, doc.length), severity: hint.type, message: hint.message };
  });
}

const container = ref<HTMLElement | null>(null);
const editableCompartment = new Compartment();
// Marks changes that came from the model, which the editor must not echo back as edits.
const fromModel = Annotation.define<boolean>();
let view: EditorView | null = null;

function editableExtensions(disabled: boolean) {
  return [EditorView.editable.of(!disabled), EditorState.readOnly.of(disabled)];
}

onMounted(() => {
  view = new EditorView({
    parent: container.value!,
    state: EditorState.create({
      doc: props.modelValue,
      extensions: [
        history(),
        keymap.of([...defaultKeymap, ...historyKeymap]),
        EditorView.lineWrapping,
        // Native spellcheck underlines, like the textarea this replaces.
        EditorView.contentAttributes.of({
          id: props.id,
          "aria-label": props.label,
          // A long text scrolls, so the keyboard must reach it even while the editor is read-only.
          tabindex: "0",
          spellcheck: "true",
          autocorrect: "on",
          autocapitalize: "on",
        }),
        djangoSyntax,
        syntaxHighlighting(highlightStyle),
        ...(props.language === "html" ? [html(), linter(lintHtml), lintGutter()] : []),
        editableCompartment.of(editableExtensions(props.disabled)),
        EditorView.updateListener.of((update) => {
          if (update.docChanged && !update.transactions.some((transaction) => transaction.annotation(fromModel))) {
            emit("update:modelValue", update.state.doc.toString());
          }
        }),
      ],
    }),
  });
});

onBeforeUnmount(() => view?.destroy());

/** Puts the cursor at the start of line `line`, scrolled into view. */
function goToLine(line: number): void {
  if (view === null) {
    return;
  }
  const { from } = view.state.doc.line(Math.min(Math.max(line, 1), view.state.doc.lines));
  view.dispatch({ selection: { anchor: from }, scrollIntoView: true });
  view.focus();
}

defineExpose({ goToLine });

watch(() => props.modelValue, (value) => {
  if (view !== null && value !== view.state.doc.toString()) {
    view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: value }, annotations: fromModel.of(true) });
  }
});

watch(() => props.disabled, (disabled) => {
  view?.dispatch({ effects: editableCompartment.reconfigure(editableExtensions(disabled)) });
});
</script>

<template>
  <div class="alx-code-editor">
    <div ref="container"></div>
  </div>
</template>

<style>
.alx-code-editor {
  --alx-cm-text: #4a4a4a;
  --alx-cm-tag: #4a7300;
  --alx-cm-attribute: #7a6400;
  --alx-cm-string: #1c6a99;
  --alx-cm-comment: #6b6b6b;
  --alx-cm-keyword: #4f45b8;
  --alx-cm-number: #9a5424;
  --alx-cm-property: #a30055;
  --alx-cm-mustache: var(--bs-code-color);
  --alx-cm-django-tag: var(--bs-purple);
}

[data-bs-theme="dark"] .alx-code-editor {
  --alx-cm-text: #d6dde3;
  --alx-cm-tag: #9be15d;
  --alx-cm-attribute: #e8d28a;
  --alx-cm-string: #5ccbff;
  --alx-cm-comment: #9fb4c4;
  --alx-cm-keyword: #a9b4ff;
  --alx-cm-number: #f0a671;
  --alx-cm-property: #ff8fb8;
  --alx-cm-mustache: #ff8fc0;
  --alx-cm-django-tag: #c8abff;
}

.alx-code-editor .cm-editor {
  height: 420px;
  border: var(--bs-border-width) solid var(--bs-border-color);
  border-radius: 0.25rem;
  font-size: 0.9rem;
  color: var(--alx-cm-text);
  background-color: var(--bs-body-bg);
}

.alx-code-editor .cm-editor.cm-focused {
  outline: none;
  border-color: var(--alx-primary-text);
  box-shadow: 0 0 0 0.2rem var(--bs-focus-ring-color);
}

.alx-code-editor .cm-editor .cm-scroller {
  overflow: auto;
  font-family: var(--bs-font-monospace);
}

.alx-code-editor .cm-editor .cm-gutters {
  color: var(--alx-cm-comment);
  background: var(--bs-tertiary-bg);
  border-right: var(--bs-border-width) solid var(--bs-border-color);
}

.alx-code-editor .cm-editor .cm-cursor {
  border-left-color: var(--alx-cm-text);
}

.alx-code-editor .cm-editor .cm-tooltip {
  color: var(--bs-body-color);
  background: var(--bs-body-bg);
  border: var(--bs-border-width) solid var(--bs-border-color);
}

.alx-code-editor .cm-mustache {
  color: var(--alx-cm-mustache);
  font-weight: 600;
}

.alx-code-editor .cm-django-tag {
  color: var(--alx-cm-django-tag);
  font-weight: 600;
}

.alx-code-editor .cm-django-comment {
  color: var(--bs-secondary-color);
  font-style: italic;
}
</style>
