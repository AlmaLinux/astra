<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";

import type { ChatKind } from "../chatLinks";
import { parseChatLine, storeChatLine, type ChatDefaults, type ChatScheme } from "../chatListCodec";

// Edits a multi-value field (stored one entry per line) as a list of rows. Chat lists add a
// protocol picker per row and show entries in their short form.
const props = withDefaults(
  defineProps<{
    modelValue: string;
    // The accessible name of each row's input.
    label: string;
    // The first row input's id, for an outside <label for>.
    inputId?: string;
    addLabel: string;
    addTitle?: string;
    // Set when a server-rendered form submits the field: a hidden textarea carries the stored value.
    name?: string;
    inputType?: "text" | "url" | "textarea";
    placeholder?: string;
    // Plain lists only: commas also separate entries (pasted URL lists).
    splitComma?: boolean;
    chat?: { kind: ChatKind; defaults: ChatDefaults };
  }>(),
  { inputId: undefined, addTitle: undefined, name: undefined, inputType: "text", placeholder: "", splitComma: false, chat: undefined },
);

const emit = defineEmits<{ "update:modelValue": [value: string] }>();

interface Row {
  key: number;
  scheme: ChatScheme;
  value: string;
}

let nextKey = 0;
const rows = ref<Row[]>([]);
const inputs = ref<HTMLElement[]>([]);

function newRow(scheme: ChatScheme = "mattermost", value = ""): Row {
  nextKey += 1;
  return { key: nextKey, scheme, value };
}

function seed(stored: string): void {
  const lines = stored.replaceAll("\r", "").split("\n");
  const { chat } = props;
  const seeded = chat
    ? lines.flatMap((line) => parseChatLine(chat.kind, line, chat.defaults) ?? []).map((row) => newRow(row.scheme, row.value))
    : lines
      .flatMap((line) => (props.splitComma ? line.split(",") : [line]))
      .map((entry) => entry.trim())
      .filter(Boolean)
      .map((entry) => newRow("mattermost", entry));
  rows.value = seeded.length > 0 ? seeded : [newRow()];
}

const stored = computed(() => {
  const { chat } = props;
  return rows.value
    .map((row) => (chat ? storeChatLine(chat.kind, row, chat.defaults) : row.value.replaceAll("\r", "").trim()))
    .filter(Boolean)
    .join("\n");
});

seed(props.modelValue);
watch(stored, (value) => emit("update:modelValue", value), { immediate: true });
// Reload only for outside changes (a refetched form); the parent echoing our own edits back must
// not rebuild the rows under the cursor.
watch(() => props.modelValue, (value) => {
  if (value !== stored.value) {
    seed(value);
  }
});

function placeholderFor(row: Row): string {
  if (props.chat?.kind === "nickname") {
    return row.scheme === "irc" ? "username" : "@username";
  }
  if (props.chat?.kind === "channel") {
    return row.scheme === "mattermost" ? "~channel" : "#channel";
  }
  return props.placeholder;
}

async function addRow(): Promise<void> {
  rows.value.push(newRow());
  await nextTick();
  inputs.value.at(-1)?.focus();
}

function removeRow(row: Row): void {
  rows.value = rows.value.filter((candidate) => candidate !== row);
}
</script>

<template>
  <div>
    <table class="table table-sm align-middle mb-2">
      <tbody>
        <tr v-for="(row, index) in rows" :key="row.key">
          <td v-if="chat" style="width: 160px;">
            <select v-model="row.scheme" class="form-select form-select-sm" aria-label="Chat protocol">
              <option value="mattermost">Mattermost</option>
              <option value="irc">IRC</option>
              <option value="matrix">Matrix</option>
            </select>
          </td>
          <td>
            <textarea
              v-if="inputType === 'textarea'"
              :id="index === 0 ? inputId : undefined"
              ref="inputs"
              v-model="row.value"
              class="form-control form-control-sm font-monospace"
              rows="2"
              :placeholder="placeholderFor(row)"
              :aria-label="label"
            />
            <input
              v-else
              :id="index === 0 ? inputId : undefined"
              ref="inputs"
              v-model="row.value"
              :type="inputType"
              class="form-control form-control-sm"
              :class="{ 'font-monospace': !chat }"
              :placeholder="placeholderFor(row)"
              :aria-label="label"
            >
          </td>
          <td style="width: 44px;" class="text-center">
            <button type="button" class="btn btn-sm btn-outline-secondary" aria-label="Remove" title="Remove this entry" @click="removeRow(row)">&times;</button>
          </td>
        </tr>
      </tbody>
    </table>
    <button type="button" class="btn btn-sm btn-outline-secondary" :title="addTitle" @click="addRow">{{ addLabel }}</button>
    <textarea v-if="name" class="d-none" :name="name" :value="stored" readonly tabindex="-1" aria-hidden="true" />
  </div>
</template>
