// One tip shows at a time across the page. Escape, or a press outside anything that has a tip,
// closes it.

import { computed, onBeforeUnmount, ref, useId } from "vue";

const openOwner = ref("");

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    openOwner.value = "";
  }
});
document.addEventListener("pointerdown", (event) => {
  if (!(event.target as Element).closest(".stats-tip-target, .stats-chart")) {
    openOwner.value = "";
  }
});

export function useTip() {
  const id = useId();
  const open = computed(() => openOwner.value === id);
  const show = (): void => {
    openOwner.value = id;
  };
  const hide = (): void => {
    if (open.value) {
      openOwner.value = "";
    }
  };
  onBeforeUnmount(hide);
  // A finger leaves the moment it is lifted, so only a mouse that leaves closes the tip.
  const leave = (event: PointerEvent): void => {
    if (event.pointerType === "mouse") {
      hide();
    }
  };
  return { open, show, hide, leave };
}
