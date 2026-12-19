<script setup lang="ts">
import { computed, onMounted, ref } from "vue";

import FormField from "../shared/components/FormField.vue";
import { formatDateInputValue, shiftIsoDay } from "../shared/dateFormatting";
import { errorMessage, getJson } from "../shared/http";
import { buildRouteUrl, readRouteParams, syncHistory } from "../shared/routeQuery";
import { renderMinutesHtml } from "./renderMinutes";
import type { MembershipMinutesBootstrap, MinutesData } from "./types";

const props = defineProps<{
  bootstrap: MembershipMinutesBootstrap;
}>();

// Today (UTC), used to prevent selecting an end date in the future.
const today = formatDateInputValue(new Date().toISOString());

// A shared link may prefill the range via ?start=&end= (valid ISO days, start not after end);
// otherwise default to the last 30 days.
const routeParams = readRouteParams(window.location.href);
const routeStart = routeParams.get("start") ?? "";
const routeEnd = routeParams.get("end") ?? "";
const hasRouteRange = shiftIsoDay(routeStart, 0) !== "" && shiftIsoDay(routeEnd, 0) !== "" && routeStart <= routeEnd;
const startDate = ref(hasRouteRange ? routeStart : shiftIsoDay(today, -30));
const endDate = ref(hasRouteRange ? routeEnd : today);

const isLoading = ref(false);
const error = ref<string | null>(null);
const minutesHtml = ref<string | null>(null);
const copied = ref(false);

const contentRef = ref<HTMLElement | null>(null);

const canSubmit = computed(
  () =>
    !isLoading.value &&
    startDate.value !== "" &&
    endDate.value !== "" &&
    startDate.value <= endDate.value &&
    endDate.value <= today,
);

async function generate(): Promise<void> {
  isLoading.value = true;
  error.value = null;
  copied.value = false;
  minutesHtml.value = null;

  // Reflect the current range in the URL so the page can be shared as a link.
  syncHistory(
    buildRouteUrl(window.location.pathname, { start: startDate.value, end: endDate.value }, { currentUrl: window.location.href }),
    false,
  );

  try {
    const url = `${props.bootstrap.apiUrl}?start=${encodeURIComponent(startDate.value)}&end=${encodeURIComponent(endDate.value)}`;
    const data = await getJson<MinutesData>(url);
    minutesHtml.value = renderMinutesHtml(data, props.bootstrap.requestUrlTemplate);
  } catch (caught) {
    error.value = errorMessage(caught, "Failed to generate minutes. Please try again.");
  } finally {
    isLoading.value = false;
  }
}

// When arriving via a shared link with a valid range, generate immediately.
onMounted(() => {
  if (hasRouteRange) {
    void generate();
  }
});

async function copyMinutes(): Promise<void> {
  const html = minutesHtml.value;
  const container = contentRef.value;
  if (!html || container === null) {
    return;
  }
  const plain = container.innerText;
  try {
    if (navigator.clipboard && "write" in navigator.clipboard && typeof ClipboardItem !== "undefined") {
      const item = new ClipboardItem({
        "text/html": new Blob([html], { type: "text/html" }),
        "text/plain": new Blob([plain], { type: "text/plain" }),
      });
      await navigator.clipboard.write([item]);
    } else if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(plain);
    } else {
      return;
    }
    copied.value = true;
    window.setTimeout(() => {
      copied.value = false;
    }, 2000);
  } catch {
    error.value = "Could not copy to the clipboard. Select the text manually instead.";
  }
}
</script>

<template>
  <div class="membership-minutes">
    <div class="card">
      <div class="card-body">
        <p class="text-muted">
          Select a date range (both days included). The minutes below are generated from the membership audit log
          and can be copied straight into the minutes document.
        </p>
        <div class="row gx-2 align-items-end">
          <FormField class="col-sm-4 col-md-3" label="Start date" input-id="minutes-start">
            <input id="minutes-start" v-model="startDate" type="date" class="form-control" :max="endDate" />
          </FormField>
          <FormField class="col-sm-4 col-md-3" label="End date" input-id="minutes-end">
            <input id="minutes-end" v-model="endDate" type="date" class="form-control" :min="startDate" :max="today" />
          </FormField>
          <div class="mb-3 col-sm-4 col-md-3">
            <button type="button" class="btn btn-primary" :disabled="!canSubmit" @click="generate">
              <span v-if="isLoading">Generating…</span>
              <span v-else>Generate minutes</span>
            </button>
          </div>
        </div>
      </div>
    </div>

    <div v-if="error" class="alert alert-danger" role="alert">{{ error }}</div>

    <div v-if="minutesHtml !== null" class="card">
      <div class="card-header d-flex justify-content-between align-items-center">
        <span>Generated minutes</span>
        <button type="button" class="btn btn-sm btn-outline-secondary" @click="copyMinutes">
          {{ copied ? "Copied!" : "Copy to clipboard" }}
        </button>
      </div>
      <div class="card-body">
        <!-- eslint-disable-next-line vue/no-v-html -- content is built and escaped in renderMinutes.ts -->
        <div ref="contentRef" class="minutes-content" v-html="minutesHtml"></div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.membership-minutes .card {
  margin-bottom: 1rem;
}

.minutes-content :deep(ul) {
  margin-bottom: 0;
}
</style>
