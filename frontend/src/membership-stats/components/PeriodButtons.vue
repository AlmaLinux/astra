<script setup lang="ts">
import { computed, ref, useTemplateRef, watch } from "vue";

import DateRangePicker from "../../shared/components/DateRangePicker.vue";
import type { Period } from "../period";
import { periodLabel } from "../period";
import { periodSummary } from "../periodSummary";

const props = defineProps<{
  period: Period;
  // The first and last day shown, which the picker starts with.
  start: string;
  end: string;
  today: string;
  requestsPerDay: number | null;
}>();

const emit = defineEmits<{ change: [period: Period] }>();

const PRESETS = [
  { days: "90", label: "Last 90 days" },
  { days: "365", label: "Last 12 months" },
  { days: "all", label: "Since the start" },
] as const;

const picking = ref(false);
const customButton = useTemplateRef<HTMLButtonElement>("customButton");

const custom = computed(() => ("from" in props.period ? props.period : null));
const customLabel = computed(() => (custom.value ? periodLabel(custom.value.from, custom.value.to) : "Custom"));
// A period that changes under the open picker, as with Back and Forward, leaves its dates behind.
// Closing it hands the focus to "Custom".
watch(
  () => props.period,
  () => (picking.value = false),
);
// While the picker is open it is the choice being made.
const chosen = computed(() => (picking.value || "from" in props.period ? "custom" : props.period.days));

function choose(period: Period): void {
  picking.value = false;
  emit("change", period);
}
</script>

<template>
  <div class="stats-period position-relative">
    <div class="stats-period-buttons" role="group" aria-label="Period">
      <button
        v-for="preset in PRESETS"
        :key="preset.days"
        type="button"
        class="btn"
        :class="chosen === preset.days ? 'btn-primary fw-bold' : 'btn-outline-secondary'"
        :aria-pressed="chosen === preset.days"
        @click="choose({ days: preset.days })"
      >
        {{ preset.label }}
      </button>
      <button
        ref="customButton"
        type="button"
        class="btn"
        :class="chosen === 'custom' ? 'btn-primary fw-bold' : 'btn-outline-secondary'"
        :aria-pressed="chosen === 'custom'"
        aria-haspopup="dialog"
        :aria-expanded="picking"
        @click="picking = true"
      >
        {{ customLabel }}
      </button>
    </div>
    <DateRangePicker
      v-if="picking"
      :start="start"
      :end="end"
      :today="today"
      :opener="customButton"
      :summary="periodSummary(requestsPerDay)"
      @apply="(from, to) => ((picking = false), emit('change', { from, to }))"
      @cancel="picking = false"
    />
  </div>
</template>

<style scoped>
.stats-period-buttons {
  display: inline-flex;
}

.stats-period-buttons > .btn {
  margin-left: -1px;
  border-radius: 0;
}

.stats-period-buttons > .btn:first-child {
  margin-left: 0;
  border-radius: var(--bs-border-radius) 0 0 var(--bs-border-radius);
}

.stats-period-buttons > .btn:last-child {
  border-radius: 0 var(--bs-border-radius) var(--bs-border-radius) 0;
}

@media (max-width: 767.98px) {
  .stats-period {
    width: 100%;
  }

  .stats-period-buttons {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0.5rem;
  }

  .stats-period-buttons > .btn {
    margin-left: 0;
    border-radius: var(--bs-border-radius);
  }
}
</style>
