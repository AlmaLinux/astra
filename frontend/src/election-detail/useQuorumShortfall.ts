import { computed, ref, watch, type Ref } from "vue";

import type { ElectionTurnoutStats } from "./types";

// The quorum shortfall a manager must acknowledge before the API lets the election be concluded or
// tallied (`confirm_without_quorum`), with what the modal needs to block and send it.
// The acknowledgement starts over each time the modal opens, so a cancelled one never carries over.
export function useQuorumShortfall(turnoutStats: () => ElectionTurnoutStats | null, action: string, isOpen: Ref<boolean>) {
  const acknowledged = ref(false);
  watch(isOpen, () => {
    acknowledged.value = false;
  });
  const shortfall = computed(() => {
    const stats = turnoutStats();
    return stats !== null && stats.quorum_required && !stats.quorum_met ? stats : null;
  });
  const blockedReason = computed(() =>
    shortfall.value !== null && !acknowledged.value ? `Confirm that you want to ${action} without quorum first.` : "",
  );
  const extraBody = computed(() => ({ confirm_without_quorum: acknowledged.value }));

  return { acknowledged, shortfall, blockedReason, extraBody };
}
