<script setup lang="ts">
// A template source field: the CodeMirror editor, loaded on demand (it is most of the compose
// card's weight), plus a hidden input that posts the content like a textarea. The input lives
// here, not in the editor, so a submit before the editor has loaded still carries the value.
import { defineAsyncComponent } from "vue";

defineProps<{
  modelValue: string;
  id: string;
  label: string;
  name: string;
  language: "html" | "text";
  disabled?: boolean;
}>();

const emit = defineEmits<{ (event: "update:modelValue", value: string): void }>();

const CodeEditor = defineAsyncComponent(() => import("./CodeEditor.vue"));
</script>

<template>
  <div>
    <CodeEditor
      :model-value="modelValue"
      :id="id"
      :label="label"
      :language="language"
      :disabled="disabled"
      @update:model-value="emit('update:modelValue', $event)"
    />
    <input type="hidden" :name="name" :value="modelValue">
  </div>
</template>
