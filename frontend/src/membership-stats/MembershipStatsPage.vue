<script setup lang="ts">
// The membership statistics: four APIs, each loaded and failing on its own. The period of the
// Members and Requests cards is kept in the page's address.
import { computed, onBeforeUnmount, onMounted, ref } from "vue";

import { shiftIsoDay } from "../shared/dateFormatting";
import { HttpError } from "../shared/http";
import { buildRouteUrl, syncHistory } from "../shared/routeQuery";
import type { MembershipStatsBootstrap } from "./bootstrap";
import AccountStepsCard from "./components/AccountStepsCard.vue";
import CountriesCard from "./components/CountriesCard.vue";
import MembersCard from "./components/MembersCard.vue";
import PeriodButtons from "./components/PeriodButtons.vue";
import RenewalsCard from "./components/RenewalsCard.vue";
import RequestsCard from "./components/RequestsCard.vue";
import SponsorshipsCard from "./components/SponsorshipsCard.vue";
import StatTiles from "./components/StatTiles.vue";
import { usePhone } from "./composables/usePhone";
import { useStatsLoad } from "./composables/useStatsLoad";
import type { AccountsPayload, PeriodPayload, RenewalsPayload, TodayPayload } from "./payloads";
import { DEFAULT_PERIOD, parsePeriod, periodQuery, type Period } from "./period";

const props = defineProps<{ bootstrap: MembershipStatsBootstrap }>();

const phone = usePhone();
const period = ref<Period>(parsePeriod(window.location.search));

/** Writes the period into the address, as a new history entry for a choice the user made. */
function writeAddress(push: boolean): void {
  const query = new URLSearchParams(periodQuery(period.value));
  syncHistory(
    buildRouteUrl(window.location.pathname, {
      days: query.get("days") ?? "",
      from: query.get("from") ?? "",
      to: query.get("to") ?? "",
    }, { currentUrl: window.location.href }),
    push,
  );
}

const today = useStatsLoad<TodayPayload>((get) => get(props.bootstrap.todayUrl));
const renewals = useStatsLoad<RenewalsPayload>((get) => get(props.bootstrap.renewalsUrl));
const accounts = useStatsLoad<AccountsPayload>((get) => get(props.bootstrap.accountsUrl));
const periodData = useStatsLoad<PeriodPayload>(async (get) => {
  const asked = period.value;
  try {
    return await get(`${props.bootstrap.periodUrl}${periodQuery(asked)}`);
  } catch (error) {
    // Dates the server refuses, such as ones in the future, give way to the default period.
    if (!(error instanceof HttpError && error.status === 400 && "from" in asked && asked === period.value)) {
      throw error;
    }
    period.value = DEFAULT_PERIOD;
    writeAddress(false);
    return get(props.bootstrap.periodUrl);
  }
});

function changePeriod(chosen: Period): void {
  if (periodQuery(chosen) === periodQuery(period.value)) {
    return;
  }
  period.value = chosen;
  writeAddress(true);
  void periodData.load();
}

function onPopState(): void {
  period.value = parsePeriod(window.location.search);
  void periodData.load();
}

onMounted(() => {
  writeAddress(false);
  window.addEventListener("popstate", onPopState);
  for (const load of [today, renewals, periodData, accounts]) {
    void load.load();
  }
});
onBeforeUnmount(() => window.removeEventListener("popstate", onPopState));

const preset = computed(() => ("from" in period.value ? "custom" : period.value.days));
// The server's day, which dates the figures; without it, the last day of a period that ends
// today, and failing that this browser's UTC day.
const serverToday = computed(
  () =>
    renewals.data?.today
    ?? (preset.value !== "custom" && periodData.data ? periodData.data.to : new Date().toISOString().slice(0, 10)),
);

/** The first and last day of the period, as loaded or as its choice means. */
const shownDays = computed(() => {
  const chosen = period.value;
  if ("from" in chosen) {
    return { start: chosen.from, end: chosen.to };
  }
  if (periodData.data) {
    return { start: periodData.data.from, end: periodData.data.to };
  }
  const end = serverToday.value;
  const month = new Date(end);
  month.setUTCMonth(month.getUTCMonth() - 11, 1);
  return { start: chosen.days === "90" ? shiftIsoDay(end, -89) : month.toISOString().slice(0, 10), end };
});

const requestsPerDay = computed(() => {
  const year = renewals.data?.received_last_year;
  return year?.days ? year.requests / year.days : null;
});
</script>

<template>
  <div class="d-flex flex-column gap-3 pb-3">
    <StatTiles :load="today" :requests-url="bootstrap.requestsUrl" />
    <RenewalsCard :load="renewals" :phone="phone" />

    <div class="d-flex flex-wrap justify-content-between align-items-center gap-2">
      <h2 class="h5 mb-0">Over time</h2>
      <PeriodButtons
        :period="period"
        :start="shownDays.start"
        :end="shownDays.end"
        :today="serverToday"
        :requests-per-day="requestsPerDay"
        @change="changePeriod"
      />
    </div>
    <MembersCard :load="periodData" :preset="preset" :today="serverToday" :phone="phone" />
    <RequestsCard :load="periodData" :phone="phone" />

    <h2 class="h5 mb-0 mt-2">Who and where, today</h2>
    <div class="row g-3 align-items-start">
      <div class="col-lg-6"><AccountStepsCard :load="accounts" /></div>
      <div class="col-lg-6"><CountriesCard :load="accounts" /></div>
    </div>
    <SponsorshipsCard :load="today" />
  </div>
</template>
