<script setup lang="ts">
import { computed, ref } from "vue";

import { STATS_COLORS } from "../../shared/chartPalette";
import { plural } from "../../shared/plural";
import type { StatsLoad } from "../composables/useStatsLoad";
import type { AccountsPayload } from "../payloads";
import { counted, formatNumber, percent } from "../words";
import StatCard from "./StatCard.vue";
import StatsTable from "./StatsTable.vue";
import TableSwitch from "./TableSwitch.vue";
import TipTarget from "./TipTarget.vue";

const props = defineProps<{ load: StatsLoad<AccountsPayload> }>();

const STEPS = [
  { key: "accounts", label: "Accounts" },
  { key: "signed_coc", label: "Signed the Code of Conduct" },
  { key: "gave_country", label: "Gave their country" },
  { key: "both", label: "Did both, so can apply" },
  { key: "individual_members", label: "Individual members" },
] as const;

const table = ref(false);
const accounts = computed(() => props.load.data?.steps.accounts ?? 0);
const steps = computed(() =>
  STEPS.map(({ key, label }) => ({ label, count: props.load.data?.steps[key] ?? 0 })),
);
const share = (count: number): string => (accounts.value ? `${(count / accounts.value) * 100}%` : "0");
</script>

<template>
  <StatCard title="From account to member" noun="accounts" :load="load" :empty="accounts ? null : 'No accounts.'">
    <template #tools>
      <TableSwitch v-model="table" />
    </template>

    <StatsTable
      v-if="table"
      class="mb-3"
      :columns="['Step', 'People', 'Share of accounts']"
      :rows="steps.map(({ label, count }) => [label, formatNumber(count), percent(count, accounts)])"
    />
    <div v-else class="d-flex flex-column gap-2 mb-3">
      <TipTarget
        v-for="step in steps"
        :key="step.label"
        :title="step.label"
        :line="`${formatNumber(step.count)} of ${counted(accounts, 'account')}, ${percent(step.count, accounts)}`"
      >
        <div class="stats-step d-flex justify-content-between gap-3">
          <span>{{ step.label }}</span>
          <strong>{{ formatNumber(step.count) }}</strong>
        </div>
        <div class="stats-track">
          <!-- A step that anyone took shows, however few of the accounts they are. -->
          <div
            class="stats-fill"
            :style="{ width: share(step.count), minWidth: step.count ? '3px' : '0', background: STATS_COLORS.blue }"
            data-tip-anchor
          />
        </div>
      </TipTarget>
    </div>
    <p v-if="load.data?.could_apply" class="stats-could-apply mb-0">
      <strong>{{ counted(load.data.could_apply, "person", "people") }} could apply today</strong>
      and {{ plural(load.data.could_apply, "hasn't", "haven't") }}.
    </p>
  </StatCard>
</template>

<style scoped>
.stats-track {
  height: 0.85rem;
  border-radius: 4px;
  background: var(--bs-tertiary-bg);
}

.stats-fill {
  height: 100%;
  border-radius: 4px;
}
</style>
