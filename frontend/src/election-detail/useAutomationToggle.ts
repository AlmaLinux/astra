import { ref, type Ref } from "vue";

import { postJson } from "../shared/http";

type AutomationField = "auto_start_enabled" | "auto_end_enabled";

interface AutomationToggleResponse {
  election?: Partial<Record<AutomationField, boolean>>;
}

const FAILURE_MESSAGE = "Unable to update election automation.";

/**
 * Flip an election's automatic start or end through its API. The caller owns the flag:
 * `onChange` receives the server's answer.
 */
export function useAutomationToggle(
  apiUrl: string,
  field: AutomationField,
  onChange: (enabled: boolean) => void,
): { busy: Ref<boolean>; error: Ref<string>; toggle: () => Promise<void> } {
  const busy = ref(false);
  const error = ref("");

  async function toggle(): Promise<void> {
    busy.value = true;
    error.value = "";
    const result = await postJson<AutomationToggleResponse>(apiUrl, undefined, FAILURE_MESSAGE);
    if (result.ok) {
      onChange(Boolean(result.data?.election?.[field]));
    } else {
      error.value = result.error;
    }
    busy.value = false;
  }

  return { busy, error, toggle };
}
