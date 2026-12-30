<script setup lang="ts">
// The line beside a form's button that repeats why it was refused, with a way to the field. Always
// rendered, so screen readers already watch it when the words arrive.
import type { FormProblem } from "../formProblems";
import { plural } from "../plural";

defineProps<{
  problem: FormProblem | null;
  // What didn't happen, e.g. "Not saved yet".
  prefix: string;
}>();
</script>

<template>
  <span role="status" class="text-danger small text-break">
    <template v-if="problem">
      {{ prefix }}: <a :href="problem.href" @click.prevent="problem.go()">{{ problem.label }}</a>{{ problem.detail }}
      <template v-if="problem.count > 1">{{ problem.count - 1 }} more {{ plural(problem.count - 1, "problem") }} to fix.</template>
    </template>
  </span>
</template>
