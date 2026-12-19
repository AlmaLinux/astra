import { computed, ref } from "vue";

import { getJson, postForm } from "../../shared/http";
import type { NoteDetails, NoteSummary } from "../types";

interface UseMembershipNotesOptions {
  requestId: number;
  summaryUrl: string;
  detailUrl: string;
  addUrl: string;
  initialOpen?: boolean;
  targetType?: string;
  target?: string;
}

export function useMembershipNotes(options: UseMembershipNotesOptions) {
  const summary = ref<NoteSummary | null>(null);
  const details = ref<NoteDetails | null>(null);
  const isOpen = ref(options.initialOpen ?? false);
  const isSummaryLoading = ref(false);
  const isDetailsLoading = ref(false);
  const isSummaryUnavailable = ref(false);
  const error = ref("");
  const postError = ref("");
  const isPosting = ref(false);

  async function fetchSummary(): Promise<void> {
    isSummaryLoading.value = true;
    isSummaryUnavailable.value = false;
    try {
      summary.value = await getJson<NoteSummary>(options.summaryUrl);
    } catch {
      isSummaryUnavailable.value = true;
    } finally {
      isSummaryLoading.value = false;
    }
  }

  async function fetchDetails(fetchOptions: { force?: boolean } = {}): Promise<void> {
    const force = fetchOptions.force ?? false;
    if (!force && details.value !== null) {
      return;
    }
    isDetailsLoading.value = true;
    error.value = "";
    try {
      details.value = await getJson<NoteDetails>(options.detailUrl);
    } catch {
      error.value = "Failed to load notes.";
    } finally {
      isDetailsLoading.value = false;
    }
  }

  async function toggle(): Promise<void> {
    isOpen.value = !isOpen.value;
  }

  async function postNote(noteAction: string, message: string): Promise<void> {
    // The message is only cleared after the round trip, so a repeated click would post it twice.
    if (isPosting.value) {
      return;
    }
    isPosting.value = true;
    postError.value = "";
    const body = new URLSearchParams({ note_action: noteAction, message });
    if (options.targetType && options.target) {
      body.set("target_type", options.targetType);
      body.set("target", options.target);
    }
    try {
      const result = await postForm(options.addUrl, body, "Failed to add note.");
      if (!result.ok) {
        postError.value = result.error || "Failed to add note.";
        return;
      }
      await Promise.all([fetchSummary(), fetchDetails({ force: true })]);
      isOpen.value = true;
    } finally {
      isPosting.value = false;
    }
  }

  const noteCount = computed(() => summary.value?.note_count ?? 0);

  function clearError(): void {
    error.value = "";
    postError.value = "";
  }

  return {
    summary,
    details,
    isOpen,
    isSummaryLoading,
    isSummaryUnavailable,
    isDetailsLoading,
    error,
    postError,
    isPosting,
    noteCount,
    fetchSummary,
    fetchDetails,
    toggle,
    postNote,
    clearError,
  };
}