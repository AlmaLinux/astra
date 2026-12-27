<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";

import { useLatestRequest } from "../shared/composables/useLatestRequest";
import { formatFixedCurrentTime } from "../shared/dateFormatting";
import { getJson } from "../shared/http";
import UserProfileGroupsPanel from "./UserProfileGroupsPanel.vue";
import UserProfileMembershipPanel from "./UserProfileMembershipPanel.vue";
import UserProfileSummary from "./UserProfileSummary.vue";
import { fillUrlTemplate, membershipRequestDetailUrl } from "../shared/urlTemplates";
import type { UserProfileActionItem, UserProfileBootstrap, UserProfileResponse, UserProfileSummaryBootstrap } from "./types";

const props = defineProps<{
  bootstrap: UserProfileBootstrap;
}>();

const payload = ref<UserProfileResponse | null>(null);
const { isLoading, error, run } = useLatestRequest();
const currentTimeLabel = ref("");
const recommendedDismissed = ref(false);
const actionMessage = ref("");
let clockIntervalId: number | null = null;

const summary = computed<UserProfileSummaryBootstrap | null>(() => {
  if (!payload.value) {
    return null;
  }
  return payload.value.summary;
});

const ACTION_COPY: Record<string, { label: string; urlLabel: string }> = {
  "coc-not-signed-alert": { label: "Sign the Community Code of Conduct", urlLabel: "Review & sign" },
  "country-code-missing-alert": { label: "Add a valid ISO 3166-1 alpha-2 country code", urlLabel: "Set country code" },
  "email-blacklisted-alert": {
    label: "We're having trouble delivering your emails: your address may have bounced or been marked as spam",
    urlLabel: "Update your email address",
  },
  "membership-action-required-alert": { label: "Help us review your membership request", urlLabel: "Add details" },
  "sponsorship-action-required-alert": { label: "Help us review your sponsorship request", urlLabel: "Add details" },
  "membership-request-recommended-alert": { label: "Request an individual membership", urlLabel: "Request a membership" },
};

function updateCurrentTime(): void {
  const timezoneName = payload.value?.summary.timezone_name || "";
  if (!timezoneName) {
    return;
  }

  try {
    currentTimeLabel.value = formatFixedCurrentTime(new Date(), timezoneName);
  } catch {
    currentTimeLabel.value = "";
  }
}

function startClock(): void {
  if (clockIntervalId !== null) {
    window.clearInterval(clockIntervalId);
  }
  updateCurrentTime();
  if (payload.value?.summary.timezone_name) {
    clockIntervalId = window.setInterval(updateCurrentTime, 1000);
  }
}

// Dismissal is remembered per profile in this browser.
const recommendedDismissKey = computed(() => {
  const username = payload.value?.summary.username || "";
  return username ? `astra:profile-recommended-dismissed:${username}` : "";
});

function loadRecommendedDismissalState(): void {
  const dismissKey = recommendedDismissKey.value;
  if (!dismissKey) {
    recommendedDismissed.value = false;
    return;
  }

  try {
    recommendedDismissed.value = window.localStorage?.getItem(dismissKey) === "1";
  } catch {
    recommendedDismissed.value = false;
  }
}

function dismissRecommended(): void {
  const dismissKey = recommendedDismissKey.value;
  recommendedDismissed.value = true;
  if (!dismissKey) {
    return;
  }

  try {
    window.localStorage?.setItem(dismissKey, "1");
  } catch {
    // Storage can be unavailable in private browsing; the visible dismissal still works for this render.
  }
}

async function load(): Promise<void> {
  await run(
    () => getJson<UserProfileResponse>(props.bootstrap.apiUrl),
    (data) => {
      payload.value = data;
      startClock();
      loadRecommendedDismissalState();
    },
    "Unable to load profile right now.",
  );
}

function actionKey(action: UserProfileActionItem): string {
  return action.id;
}

function actionLabel(action: UserProfileActionItem): string {
  return ACTION_COPY[action.id]?.label || action.id;
}

function actionUrlLabel(action: UserProfileActionItem): string {
  return ACTION_COPY[action.id]?.urlLabel || "Open";
}

function actionHref(action: UserProfileActionItem): string {
  switch (action.id) {
    case "coc-not-signed-alert":
      return action.agreement_cn
        ? fillUrlTemplate(props.bootstrap.agreementsUrlTemplate, "__agreement_cn__", action.agreement_cn)
        : "";
    case "country-code-missing-alert":
      return props.bootstrap.settingsCountryCodeUrl;
    case "email-blacklisted-alert":
      return props.bootstrap.settingsEmailsUrl;
    case "membership-action-required-alert":
    case "sponsorship-action-required-alert":
      return typeof action.request_id === "number"
        ? membershipRequestDetailUrl(action.request_id)
        : "";
    case "membership-request-recommended-alert":
      return props.bootstrap.membershipRequestUrl;
    default:
      return "";
  }
}

async function onMembershipChanged(message: string): Promise<void> {
  actionMessage.value = message;
  await load();
}

onMounted(async () => {
  await load();
});

onBeforeUnmount(() => {
  if (clockIntervalId !== null) {
    window.clearInterval(clockIntervalId);
  }
});
</script>

<template>
  <div data-user-profile-page-vue-root>
    <div v-if="error" class="text-muted mb-3">{{ error }}</div>
    <div v-else-if="isLoading && !payload" class="text-muted mb-3">Loading profile...</div>
    <template v-else-if="payload && summary">
      <div v-if="actionMessage" class="alert alert-success mb-3" role="status" data-test="user-profile-action-message">{{ actionMessage }}</div>
      <div
        v-if="payload.account_setup.required_actions.length"
        id="account-setup-required-alert"
        class="alert mb-3"
        :class="payload.account_setup.required_is_rfi ? 'alert-warning' : 'alert-danger'"
        role="alert"
      >
        <div class="fw-bold mb-1">Action required</div>
        <ul class="mb-0 ps-3">
          <li v-for="action in payload.account_setup.required_actions" :key="actionKey(action)">
            {{ actionLabel(action) }}
            <a :href="actionHref(action)">{{ actionUrlLabel(action) }}</a>
          </li>
        </ul>
      </div>

      <div
        v-if="payload.account_setup.recommended_actions.length && !recommendedDismissed"
        id="account-setup-recommended-alert"
        class="alert alert-info alert-dismissible fade show mb-3"
        role="alert"
      >
        <button type="button" class="btn-close" aria-label="Close" data-bs-dismiss="alert" @click="dismissRecommended"></button>
        <div class="fw-bold mb-1">Recommended</div>
        <ul class="mb-0 ps-3">
          <li v-for="action in payload.account_setup.recommended_actions" :key="actionKey(action)">
            {{ actionLabel(action) }}
            <a :href="actionHref(action)">{{ actionUrlLabel(action) }}</a>
          </li>
        </ul>
      </div>

      <div class="row">
        <div class="col-md-4">
          <UserProfileSummary
            :bootstrap="summary"
            :chat-config="bootstrap.chatConfig"
            :current-time-label="currentTimeLabel"
            :settings-profile-url="bootstrap.settingsProfileUrl"
          />
        </div>
        <div class="col-md-8">
          <UserProfileMembershipPanel
            :membership="payload.membership"
            :timezone-name="summary.timezone_name"
            :membership-history-url-template="bootstrap.membershipHistoryUrlTemplate"
            :membership-request-url="bootstrap.membershipRequestUrl"
            :membership-management="bootstrap.membershipManagement"
            :membership-notes="bootstrap.membershipNotes"
            @membership-changed="onMembershipChanged"
          />
          <UserProfileGroupsPanel
            :bootstrap="payload.groups"
            :agreements-url-template="bootstrap.agreementsUrlTemplate"
            :agreement-detail-url-template="bootstrap.agreementDetailUrlTemplate"
            :groups-url="bootstrap.groupsUrl"
          />
        </div>
      </div>
    </template>
  </div>
</template>