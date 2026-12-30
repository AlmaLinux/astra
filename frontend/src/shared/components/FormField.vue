<script setup lang="ts">
import { computed, onMounted, onUnmounted, onUpdated, useTemplateRef } from "vue";

import { dropSpareReason } from "../fieldMessages";

/**
 * One labelled form control: label with the required marker, the control (default slot), help
 * text (`helpText` or the `help` slot) and the field's errors. Server-described fields pass
 * `field`; an explicit `inputId`, `required` or `errors` wins over it. Other attributes (`id`,
 * `class`) land on the wrapper.
 *
 * A control in error gets `aria-invalid` and is described by the help text and the messages.
 */
const props = withDefaults(
  defineProps<{
    label: string;
    field?: { id: string; required: boolean; errors: string[] } | null;
    // The control's id, which the label points at.
    inputId?: string;
    required?: boolean;
    errors?: string[];
    helpText?: string;
    // A checkbox: the control comes before its label.
    check?: boolean;
    // For a cell of a table, whose column heading already shows the name.
    labelHidden?: boolean;
  }>(),
  // Without an explicit undefined default Vue casts an absent boolean to false, which would hide field.required.
  { required: undefined },
);

const controlId = computed(() => props.inputId ?? props.field?.id);
const isRequired = computed(() => props.required ?? props.field?.required ?? false);
const fieldErrors = computed(() => props.errors ?? props.field?.errors ?? []);

const root = useTemplateRef<HTMLElement>("root");

// Set from the DOM: the controls are the page's, and the client-side checks mark them there directly.
function describeControls(): void {
  const wrapper = root.value;
  const prefix = controlId.value;
  if (!wrapper || !prefix) {
    return;
  }
  const help = wrapper.querySelector<HTMLElement>(":scope > .form-text");
  if (help) {
    help.id = `${prefix}-help`;
  }
  // One message per field: the page's own, rendered after the browser's reason, replaces it.
  dropSpareReason(wrapper);
  // `d-none`: what the server said about a value edited since.
  const messages = [...wrapper.querySelectorAll<HTMLElement>(".invalid-feedback:not(.d-none)")];
  messages.forEach((message, index) => {
    message.id = `${prefix}-error-${index}`;
  });
  // `d-block` messages always show; the others only beside an invalid control.
  const shown = messages.filter((message) => message.classList.contains("d-block"));
  const own = (id: string): boolean => id === `${prefix}-help` || id.startsWith(`${prefix}-error-`);

  const controls = [...wrapper.querySelectorAll<HTMLElement>("input, select, textarea, [contenteditable='true']")];
  // A list marks its refused rows itself; the message is then not about the first one.
  const anyMarked = controls.some((control) => control.classList.contains("is-invalid"));
  for (const control of controls) {
    const marked = control.classList.contains("is-invalid");
    const invalid = marked || (control.id === prefix && shown.length > 0 && !anyMarked);
    const others = (control.getAttribute("aria-describedby") ?? "").split(" ").filter((id) => id && !own(id));
    const described = invalid ? [help, ...(marked ? messages : shown)].flatMap((element) => element?.id ?? []) : [];
    const ids = [...others, ...described].join(" ");
    if (invalid) {
      control.setAttribute("aria-invalid", "true");
    } else {
      control.removeAttribute("aria-invalid");
    }
    if (ids) {
      control.setAttribute("aria-describedby", ids);
    } else {
      control.removeAttribute("aria-describedby");
    }
  }
}

let observer: MutationObserver | undefined;

onMounted(() => {
  observer = new MutationObserver(describeControls);
  observer.observe(root.value!, { subtree: true, childList: true, attributeFilter: ["class"] });
  describeControls();
});
onUpdated(describeControls);
onUnmounted(() => observer?.disconnect());
</script>

<template>
  <div ref="root" :class="check ? 'form-check mb-3' : 'mb-3'" data-form-field>
    <slot v-if="check" />
    <label :class="labelHidden ? 'visually-hidden' : check ? 'form-check-label' : 'form-label'" :for="controlId">
      {{ label }}
      <template v-if="isRequired">
        <span class="form-required-indicator text-danger fw-bold ms-1" title="Required" aria-hidden="true">*</span>
        <span class="visually-hidden">Required</span>
      </template>
    </label>
    <slot v-if="!check" />
    <small v-if="helpText || $slots.help" class="form-text text-muted"><slot name="help">{{ helpText }}</slot></small>
    <div v-for="error in fieldErrors" :key="error" class="invalid-feedback d-block">{{ error }}</div>
  </div>
</template>
