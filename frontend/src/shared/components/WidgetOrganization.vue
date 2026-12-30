<script setup lang="ts">
import { membershipTierClass } from "../membershipPresentation";

export interface WidgetOrganizationMembership {
  code: string;
  name: string;
}

const props = defineProps<{
  name: string;
  status: string;
  detailUrl: string;
  logoUrl?: string;
  linkToDetail: boolean;
  memberships: WidgetOrganizationMembership[];
  // Drops the widget's own card, for a page that already puts it in one.
  plain?: boolean;
}>();
</script>

<template>
  <div :class="{ 'card card-body mb-4 px-2 py-3 card-widget widget-user position-relative': !props.plain }">
    <div v-if="props.status === 'unclaimed'" class="ribbon-wrapper organization-status-ribbon-widget">
      <div class="ribbon text-bg-warning">Unclaimed</div>
    </div>
    <div class="d-flex align-items-center">
      <div class="flex-shrink-0 me-3" :class="{ 'ms-1': !props.plain }">
        <!-- Logos keep a white tile in both themes: transparent ones are drawn for a light background. -->
        <template v-if="props.linkToDetail">
          <a :href="props.detailUrl" :aria-label="props.name">
            <img
              v-if="props.logoUrl"
              :src="props.logoUrl"
              :alt="`${props.name} logo`"
              class="rounded-3 shadow-sm"
              style="width: 50px; height: 50px; object-fit: contain; background: #fff;"
            >
            <span
              v-else
              class="rounded-3 shadow-sm d-inline-flex align-items-center justify-content-center text-bg-secondary"
              style="width: 50px; height: 50px;"
            >
              <i class="fas fa-building" />
            </span>
          </a>
        </template>
        <template v-else>
          <img
            v-if="props.logoUrl"
            :src="props.logoUrl"
            :alt="`${props.name} logo`"
            class="rounded-3 shadow-sm"
            style="width: 50px; height: 50px; object-fit: contain; background: #fff;"
          >
          <span
            v-else
            class="rounded-3 shadow-sm d-inline-flex align-items-center justify-content-center text-bg-secondary"
            style="width: 50px; height: 50px;"
          >
            <i class="fas fa-building" />
          </span>
        </template>
      </div>

      <div class="flex-grow-1 ms-2">
        <div class="my-0 fw-bold text-break">
          <a v-if="props.linkToDetail" :href="props.detailUrl">{{ props.name }}</a>
          <template v-else>{{ props.name }}</template>
        </div>
        <!-- What the page says about this organization goes directly under its name. -->
        <slot />
        <!-- Empty, it still holds the height that keeps the cards of a grid alike. -->
        <div v-if="!props.plain || props.memberships.length" class="mt-1 organization-widget-memberships">
          <span
            v-for="membership in props.memberships"
            :key="membership.code"
            :class="[membershipTierClass(membership.code), 'rounded-pill p-2 organization-widget-badge']"
          >{{ membership.name }}</span>
        </div>
      </div>

      <div v-if="$slots.action" class="flex-shrink-0 ms-3">
        <slot name="action" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.organization-widget-badge {
  margin-right: 0.375rem;
}
</style>
