<script setup lang="ts">
import { computed } from "vue";

import { userProfileUrl } from "../urlTemplates";

interface WidgetUserAction {
  key: string;
  ariaLabel: string;
  title: string;
  buttonClass: string;
  iconClass: string;
  disabled?: boolean;
  onClick: () => void;
}

const props = defineProps<{
  username: string;
  fullName?: string;
  avatarUrl?: string;
  dimmed?: boolean;
  secondaryText?: string;
  actions?: WidgetUserAction[];
}>();

const profileUrl = computed(() => userProfileUrl(props.username));
</script>

<template>
  <div class="card card-body mb-4 px-2 py-3 card-widget widget-user">
    <!-- The buttons have their own place beside the name, or under it where the card is narrow. -->
    <div class="d-flex align-items-start flex-wrap" style="gap: .5rem;">
      <div
        class="d-flex align-items-center flex-grow-1"
        :class="{ 'text-muted': props.dimmed }"
        :style="{ minWidth: '0', flexBasis: '10rem', opacity: props.dimmed ? '0.55' : undefined }"
      >
        <div class="flex-shrink-0 ms-1 me-3">
          <a :href="profileUrl">
            <img
              v-if="props.avatarUrl"
              :src="props.avatarUrl"
              width="50"
              height="50"
              class="rounded-circle shadow-sm"
              style="object-fit: cover;"
              alt="User Avatar"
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

        <div class="flex-grow-1 ms-2 text-break" style="min-width: 0;">
          <div class="my-0 fw-bold">
            <a :href="profileUrl">{{ props.username }}</a>
          </div>
          <div v-if="props.fullName">{{ props.fullName }}</div>
          <div v-if="props.secondaryText" class="small">{{ props.secondaryText }}</div>
        </div>
      </div>

      <!-- The first action sits at the card's edge. -->
      <div v-if="props.actions?.length" class="d-flex flex-row-reverse ms-auto" style="gap: .5rem;">
        <button
          v-for="action in props.actions"
          :key="action.key"
          type="button"
          :class="action.buttonClass"
          :aria-label="action.ariaLabel"
          :title="action.title"
          :disabled="action.disabled"
          @click="action.onClick()"
        >
          <i :class="action.iconClass"></i>
        </button>
      </div>
    </div>
  </div>
</template>
