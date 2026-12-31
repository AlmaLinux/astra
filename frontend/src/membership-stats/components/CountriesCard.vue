<script setup lang="ts">
import { computed, ref } from "vue";

import { STATS_COLORS } from "../../shared/chartPalette";
import { countryDisplayName } from "../../shared/countryName";
import { plural } from "../../shared/plural";
import type { StatsLoad } from "../composables/useStatsLoad";
import type { AccountsPayload } from "../payloads";
import { counted, formatNumber, percent } from "../words";
import SegmentedSwitch from "./SegmentedSwitch.vue";
import StatCard from "./StatCard.vue";
import TipTarget from "./TipTarget.vue";

const props = defineProps<{ load: StatsLoad<AccountsPayload> }>();

const SHOWN = 8;
const LISTS = [
  { value: "members", label: "Members" },
  { value: "accounts", label: "All accounts" },
] as const;

const which = ref<"members" | "accounts">("members");
const all = ref(false);

const list = computed(() => props.load.data?.countries[which.value]);
const noun = computed(() => (which.value === "members" ? "member" : "account"));
const countries = computed(() => list.value?.countries ?? []);
const shown = computed(() => (all.value ? countries.value : countries.value.slice(0, SHOWN)));
const more = computed(() => countries.value.length - SHOWN);
const most = computed(() => Math.max(1, ...countries.value.map(({ count }) => count)));
</script>

<template>
  <StatCard title="Country of residence" noun="countries" :load="load">
    <template #tools>
      <SegmentedSwitch v-model="which" label="Whose countries" :options="[...LISTS]" />
    </template>

    <p v-if="!list?.total" class="text-body-secondary mb-0">
      <!-- Organizations can be members too; this list is of people. -->
      {{ which === "members" ? "No people are members yet." : "No accounts." }}
    </p>
    <template v-else>
      <div class="d-flex flex-column">
        <TipTarget
          v-for="country in shown"
          :key="country.code"
          :title="countryDisplayName(country.code)"
          :line="`${formatNumber(country.count)} of ${counted(list.total, noun)}, ${percent(country.count, list.total)}`"
        >
          <div class="stats-country py-1">
            <span class="stats-country-name">{{ countryDisplayName(country.code) }}</span>
            <span class="stats-country-track">
              <span
                class="stats-country-fill"
                :style="{ width: `${(country.count / most) * 100}%`, background: STATS_COLORS.blue }"
                data-tip-anchor
              />
            </span>
            <strong class="text-end">{{ formatNumber(country.count) }}</strong>
          </div>
        </TipTarget>
      </div>
      <div class="d-flex flex-wrap justify-content-between align-items-baseline column-gap-3 mt-2">
        <button v-if="more > 0" type="button" class="btn btn-link p-0" @click="all = !all">
          {{ all ? "Show fewer" : `Show ${more} more ${plural(more, "country", "countries")}` }}
        </button>
        <span v-if="list.without_country" class="small text-body-secondary ms-auto">
          {{ counted(list.without_country, noun) }} {{ plural(list.without_country, "hasn't", "haven't") }} given one.
        </span>
      </div>
    </template>
  </StatCard>
</template>

<style scoped>
.stats-country {
  display: grid;
  grid-template-columns: minmax(0, 8rem) minmax(0, 1fr) 3rem;
  align-items: center;
  gap: 0.75rem;
}

.stats-country-name {
  overflow-wrap: anywhere;
}

.stats-country-fill {
  display: block;
  /* A country with one person beside one with hundreds still shows. */
  min-width: 3px;
  height: 0.85rem;
  border-radius: 0 4px 4px 0;
}
</style>
