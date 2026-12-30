<script setup lang="ts">
// A grid card with its action buttons beside the content, or under it where the card is narrow.
export interface CardAction {
  key: string;
  ariaLabel: string;
  title: string;
  buttonClass: string;
  iconClass: string;
  disabled?: boolean;
  onClick: () => void;
}

defineProps<{
  actions?: CardAction[];
}>();
</script>

<template>
  <div class="card card-body mb-4 px-2 py-3">
    <div class="d-flex align-items-start flex-wrap" style="gap: .5rem;">
      <div class="flex-grow-1 text-break" style="min-width: 0; flex-basis: 10rem;">
        <slot />
      </div>

      <!-- The first action sits at the card's edge. -->
      <div v-if="actions?.length" class="d-flex flex-row-reverse ms-auto" style="gap: .5rem;">
        <button
          v-for="action in actions"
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
