<script setup lang="ts">
// Bootstrap modal markup driven by Vue rather than Bootstrap's JS: the caller renders it
// with v-if and removes it on `close`. Escape, a backdrop click and the header close
// button all emit `close`, unless `dismissible` is off for work that must not be interrupted.
// `staticBackdrop` keeps only the close button, for dialogs whose state a stray click would lose.
import { onBeforeUnmount, onMounted, useId } from "vue";

const props = withDefaults(
  defineProps<{
    id?: string;
    title?: string;
    size?: "sm" | "lg" | "xl";
    // Keeps header and footer in view and scrolls the body instead.
    scrollable?: boolean;
    dismissible?: boolean;
    staticBackdrop?: boolean;
    // Renders .modal-content as a <form> so footer buttons can submit the body's fields.
    form?: boolean;
    dialogStyle?: string;
    footerClass?: string;
  }>(),
  {
    id: undefined,
    title: "",
    size: undefined,
    scrollable: false,
    dismissible: true,
    staticBackdrop: false,
    form: false,
    dialogStyle: undefined,
    footerClass: "",
  },
);

const emit = defineEmits<{
  (event: "close"): void;
  (event: "submit"): void;
}>();

const titleId = `${props.id ?? useId()}-title`;

function dismiss(): void {
  if (props.dismissible && !props.staticBackdrop) {
    emit("close");
  }
}

function onKeydown(event: KeyboardEvent): void {
  // Widgets inside the modal (select2, editors) mark the Escape they consumed themselves.
  if (event.key === "Escape" && !event.defaultPrevented) {
    dismiss();
  }
}

onMounted(() => window.addEventListener("keydown", onKeydown));
onBeforeUnmount(() => window.removeEventListener("keydown", onKeydown));
</script>

<template>
  <div
    :id="id"
    class="modal d-block"
    tabindex="-1"
    role="dialog"
    aria-modal="true"
    :aria-labelledby="titleId"
    style="background: rgba(0, 0, 0, 0.5);"
    @click.self="dismiss"
  >
    <div
      class="modal-dialog"
      :class="{ [`modal-${size}`]: size, 'modal-dialog-scrollable': scrollable }"
      role="document"
      :style="dialogStyle"
    >
      <component :is="form ? 'form' : 'div'" class="modal-content" @submit.prevent="emit('submit')">
        <div class="modal-header">
          <h5 :id="titleId" class="modal-title"><slot name="title">{{ title }}</slot></h5>
          <button v-if="dismissible" type="button" class="btn-close" aria-label="Close" title="Close dialog" @click="emit('close')"></button>
        </div>
        <div class="modal-body"><slot /></div>
        <div v-if="$slots.footer" class="modal-footer" :class="footerClass"><slot name="footer" /></div>
      </component>
    </div>
  </div>
</template>
