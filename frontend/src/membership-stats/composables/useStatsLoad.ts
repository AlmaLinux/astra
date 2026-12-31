import { computed, reactive, shallowRef } from "vue";

import { useLatestRequest } from "../../shared/composables/useLatestRequest";
import { getJson } from "../../shared/http";

/**
 * One API's answer for the cards that show it. A new load keeps the last answer until its own
 * arrives, and only the newest load's outcome counts.
 */
export function useStatsLoad<T>(request: (get: typeof getJson<T>) => Promise<T>) {
  const data = shallowRef<T | null>(null);
  const latest = useLatestRequest();

  async function load(): Promise<void> {
    await latest.run(
      () => request(getJson<T>),
      (answer) => (data.value = answer),
      "failed",
    );
  }

  return reactive({
    data,
    loading: latest.isLoading,
    failed: computed(() => latest.error.value !== ""),
    load,
  });
}

export type StatsLoad<T> = {
  readonly data: T | null;
  readonly loading: boolean;
  readonly failed: boolean;
  load(): Promise<void>;
};
