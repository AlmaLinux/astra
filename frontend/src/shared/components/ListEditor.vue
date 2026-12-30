<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";

import type { ChatKind } from "../chatLinks";
import type { ChatDefaults, ChatScheme } from "../chatListCodec";
import { formatListValue, parseListValue } from "../listValue";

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
    // The server refused the list.
    invalid?: boolean;
    // Which lines of the sent value it refused; without them every row is marked.
    refusedLines?: number[];
  }>(),
  { inputId: undefined, addTitle: undefined, name: undefined, inputType: "text", placeholder: "", splitComma: false, chat: undefined, refusedLines: undefined },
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
  const seeded = parseListValue(stored, props).map((row) => newRow(row.scheme, row.value));
  rows.value = seeded.length > 0 ? seeded : [newRow()];
}

const stored = computed(() => formatListValue(rows.value, props));
// The chat services picked, blank rows included: help text depends on them.
const schemes = computed(() => [...new Set(rows.value.map((row) => row.scheme))]);

seed(props.modelValue);
watch(stored, (value) => emit("update:modelValue", value), { immediate: true });
// Reload only for outside changes (a refetched form); the parent echoing our own edits back must
// not rebuild the rows under the cursor.
watch(() => props.modelValue, (value) => {
  if (value !== stored.value) {
    seed(value);
  }
});

// The rows holding the refused lines, kept by row so that adding or removing one moves no mark.
const refusedRows = ref<Set<number> | null>(null);
watch(() => props.refusedLines, (refused) => {
  if (refused === undefined) {
    refusedRows.value = null;
    return;
  }
  // The server counts the non-blank lines of what was sent; a row may hold several.
  let next = 0;
  refusedRows.value = new Set(rows.value.flatMap((row) => {
    const first = next;
    next += row.value.split(/\r\n|\r|\n/).filter((line) => line.trim()).length;
    return refused.some((line) => line >= first && line < next) ? [row.key] : [];
  }));
});

function isRefused(row: Row): boolean {
  return props.invalid === true && (refusedRows.value === null || refusedRows.value.has(row.key));
}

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
        <!-- Below `sm` a chat row wraps, so the name or channel gets the full width. -->
        <tr v-for="(row, index) in rows" :key="row.key" :class="{ 'chat-row d-flex flex-wrap d-sm-table-row': chat }">
          <td v-if="chat" style="width: 160px;">
            <select v-model="row.scheme" class="form-select form-select-sm" aria-label="Chat protocol">
              <option value="mattermost">Mattermost</option>
              <option value="irc">IRC</option>
              <option value="matrix">Matrix</option>
            </select>
          </td>
          <td :class="{ 'col-12 col-sm-auto order-last': chat }">
            <textarea
              v-if="inputType === 'textarea'"
              :id="index === 0 ? inputId : undefined"
              ref="inputs"
              v-model="row.value"
              class="form-control form-control-sm font-monospace"
              :class="{ 'is-invalid': isRefused(row) }"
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
              :class="{ 'font-monospace': !chat, 'is-invalid': isRefused(row) }"
              :placeholder="placeholderFor(row)"
              :aria-label="label"
            >
          </td>
          <td style="width: 44px;" class="text-center" :class="{ 'ms-auto': chat }">
            <button type="button" class="btn btn-sm btn-outline-secondary" :aria-label="row.value.trim() ? `Remove ${row.value.trim()}` : 'Remove empty row'" title="Remove this entry" @click="removeRow(row)">&times;</button>
          </td>
        </tr>
      </tbody>
    </table>
    <slot name="help" :schemes="schemes" />
    <button type="button" class="btn btn-sm btn-outline-secondary" :title="addTitle" @click="addRow">{{ addLabel }}</button>
    <textarea v-if="name" class="d-none" :name="name" :value="stored" readonly tabindex="-1" aria-hidden="true" />
  </div>
</template>
