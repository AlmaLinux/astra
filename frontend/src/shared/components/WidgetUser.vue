<script setup lang="ts">
import { computed } from "vue";

import { userProfileUrl } from "../urlTemplates";
import ActionCard, { type CardAction } from "./ActionCard.vue";

const props = defineProps<{
  username: string;
  fullName?: string;
  avatarUrl?: string;
  dimmed?: boolean;
  secondaryText?: string;
  actions?: CardAction[];
}>();

const profileUrl = computed(() => userProfileUrl(props.username));
</script>

<template>
  <ActionCard class="card-widget widget-user" :actions="props.actions">
    <div class="d-flex align-items-center" :class="{ 'text-muted': props.dimmed }">
      <!-- Only the picture is faded: faded text loses its contrast. -->
      <div class="flex-shrink-0 ms-1 me-3" :class="{ 'opacity-50': props.dimmed }">
        <a :href="profileUrl">
          <img
            v-if="props.avatarUrl"
            :src="props.avatarUrl"
            width="50"
            height="50"
            class="rounded-circle shadow-sm"
            style="object-fit: cover;"
            alt="User avatar"
          >
          <span
            v-else
            class="rounded-circle shadow-sm d-inline-flex align-items-center justify-content-center text-bg-secondary"
            style="width: 50px; height: 50px;"
          >
            <i class="far fa-user" />
          </span>
        </a>
      </div>

      <div class="flex-grow-1 ms-2" style="min-width: 0;">
        <div class="my-0 fw-bold">
          <a :href="profileUrl">{{ props.username }}</a>
        </div>
        <div v-if="props.fullName">{{ props.fullName }}</div>
        <div v-if="props.secondaryText" class="small">{{ props.secondaryText }}</div>
      </div>
    </div>
  </ActionCard>
</template>
