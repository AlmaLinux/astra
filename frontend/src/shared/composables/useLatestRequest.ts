import { ref } from "vue";

/**
 * Loading state for data a page may re-request before the previous answer arrives (paging,
 * searching, back/forward, refreshing after an action). Only the newest request's outcome is
 * applied, so a slow answer to an outdated request can never overwrite the page.
 */
export function useLatestRequest() {
  const isLoading = ref(false);
  const error = ref("");
  let latestId = 0;

  /**
   * Run `request` and hand its result to `apply`, unless a newer run started meanwhile.
   * A failure of the newest run shows `failureMessage` (or what it derives from the error)
   * and resolves false; every other outcome resolves true.
   */
  async function run<T>(
    request: () => Promise<T>,
    apply: (result: T) => void,
    failureMessage: string | ((error: unknown) => string),
  ): Promise<boolean> {
    const id = ++latestId;
    isLoading.value = true;
    error.value = "";
    try {
      const result = await request();
      if (id === latestId) {
        apply(result);
      }
      return true;
    } catch (caught) {
      if (id !== latestId) {
        return true;
      }
      error.value = typeof failureMessage === "string" ? failureMessage : failureMessage(caught);
      return false;
    } finally {
      if (id === latestId) {
        isLoading.value = false;
      }
    }
  }

  return { isLoading, error, run };
}
