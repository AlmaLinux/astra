<script setup lang="ts">
// What the server found wrong with the message, said beside the Send button.
import { computed } from "vue";

import { plural } from "../shared/plural";
import type { EmailCheck, TemplateMistake } from "./types";

const props = defineProps<{
  check: EmailCheck;
  recipientCount: number;
}>();

const emit = defineEmits<{
  fix: [];
  goTo: [part: "subject" | "html" | "text", line: number];
}>();

const partNames = { subject: "The subject", html: "The HTML version", text: "The text version" };

function where(mistake: TemplateMistake): string {
  const subject = mistake.part === null ? "The email" : partNames[mistake.part];
  return `${subject} has a mistake${mistake.line === null ? "" : ` on line ${mistake.line}`}:`;
}

function what(mistake: TemplateMistake): string {
  return mistake.tag === null ? mistake.message : `{% ${mistake.tag} %} is never closed with {% ${mistake.end_tag} %}.`;
}

function variable(name: string): string {
  return `{{ ${name} }}`;
}

const inAll = computed(() => (
  props.recipientCount === 1 ? "in the email" : `in all ${props.recipientCount} emails`
));
const fixable = computed(() => props.check.unknown_variables.some((unknown) => unknown.suggestion !== null));
</script>

<template>
  <div v-if="check.errors.length" class="alert alert-danger w-100 mb-0" role="alert">
    <div v-for="mistake in check.errors" :key="`${mistake.part}-${mistake.line}`">
      <b>{{ where(mistake) }}</b> {{ what(mistake) }}
      <button
        v-if="mistake.part !== null && mistake.line !== null"
        type="button"
        class="btn btn-link alert-link p-0 align-baseline"
        @click="emit('goTo', mistake.part, mistake.line)"
      >Go to line {{ mistake.line }}</button>
    </div>
  </div>
  <template v-else>
    <div v-if="check.unknown_variables.length" class="alert alert-warning w-100 mb-0" role="alert">
      <div v-for="unknown in check.unknown_variables" :key="unknown.name">
        <b>{{ variable(unknown.name) }} isn't a variable here.</b> It will be left empty {{ inAll }}.
        <template v-if="unknown.suggestion">Did you mean <code>{{ variable(unknown.suggestion) }}</code>?</template>
      </div>
      <button v-if="fixable" type="button" class="btn btn-primary mt-2" @click="emit('fix')">Fix it</button>
    </div>
    <div v-if="check.empty_variables.length" class="w-100 text-center text-muted">
      <div v-for="empty in check.empty_variables" :key="empty.name">
        {{ empty.name }} is empty for {{ empty.count }} {{ plural(empty.count, "person", "people") }}.
      </div>
    </div>
  </template>
</template>
