import { computed, onBeforeUnmount, ref, type ComputedRef, type Ref } from "vue";

import { errorMessage, getJson, HttpError } from "../shared/http";
import { mailAwaitingDelivery, type MailProgress, type MailProgressResponse } from "./types";

const POLL_INTERVAL_MS = 1000;
const DELIVERY_POLL_INTERVAL_MS = 5000;
const MAX_BACKOFF_MS = 30_000;
// With the backoff above, nine failures in a row span about 2.5 minutes of an unreachable server.
const MAX_CONSECUTIVE_FAILURES = 9;
const LOST_CONTACT_MESSAGE = "Lost contact with the server. The delivery carries on regardless; reopen this page to follow it.";

export interface MailProgressTracker {
  progress: Ref<MailProgress | null>;
  percent: ComputedRef<number>;
  /** The run reached a terminal state: done, failed or stalled. */
  finished: ComputedRef<boolean>;
  failed: ComputedRef<boolean>;
  /** Show the seeded record and poll until the run reaches a terminal state. */
  track: (initial: MailProgress) => void;
  /** Adopt whatever run the server already has for this operator, if any. */
  adopt: () => Promise<void>;
  reset: () => void;
}

/**
 * Follow a bulk email run started by this operator (election emails, invitations, Send Mail).
 *
 * Polling stops on its own once the run finishes and nothing is waiting for delivery any more,
 * when the progress record has expired, or when the component goes away (or on `reset`).
 * `finished` does not wait for delivery: the operator can continue while emails are still queued.
 */
export function useMailProgress(progressApiUrl: string, onExpired: () => void): MailProgressTracker {
  const progress = ref<MailProgress | null>(null);
  let pollTimer: number | undefined;

  const percent = computed(() => {
    const current = progress.value;
    if (current === null || current.total <= 0) {
      return 0;
    }
    return Math.min(100, Math.round((current.processed / current.total) * 100));
  });

  const finished = computed(() => progress.value !== null && progress.value.state !== "running");
  const failed = computed(() => progress.value !== null && (progress.value.state === "failed" || progress.value.state === "stalled"));

  let consecutiveFailures = 0;
  // Changes whenever another run is followed, or none is any more.
  let followId = 0;

  function schedulePoll(): void {
    const current = progress.value;
    const awaitingDelivery = current !== null && mailAwaitingDelivery(current);
    if (finished.value && !awaitingDelivery) {
      return;
    }
    // Back off while the server is unreachable (1 s, 2 s, 4 s ... capped). Once everything is
    // queued the counts only change as post_office delivers, so check less often.
    const interval = awaitingDelivery ? DELIVERY_POLL_INTERVAL_MS : POLL_INTERVAL_MS;
    const delay = Math.min(interval * 2 ** consecutiveFailures, MAX_BACKOFF_MS);
    pollTimer = window.setTimeout(poll, delay);
  }

  // Ends the wait without a server verdict: shown like a stalled run so the operator can leave
  // the dialog. The run itself carries on server-side.
  function giveUp(message: string): void {
    if (progress.value !== null) {
      progress.value = { ...progress.value, state: "stalled", message };
    }
  }

  // Also makes an answer still on its way count for nothing, or it would bring the run back.
  function stopFollowing(): void {
    window.clearTimeout(pollTimer);
    followId += 1;
  }

  async function poll(): Promise<void> {
    const id = followId;
    try {
      const payload = await getJson<MailProgressResponse>(progressApiUrl);
      if (id !== followId) {
        return;
      }
      consecutiveFailures = 0;
      if (payload.mail_progress == null) {
        // The progress record expired; the run is no longer observable.
        onExpired();
        return;
      }
      progress.value = payload.mail_progress;
    } catch (error) {
      if (id !== followId) {
        return;
      }
      // Access answers never recover by waiting (the session expired, the permission was revoked,
      // the run is gone).
      if (error instanceof HttpError && [401, 403, 404].includes(error.status)) {
        giveUp(errorMessage(error, LOST_CONTACT_MESSAGE));
        return;
      }
      consecutiveFailures += 1;
      if (consecutiveFailures >= MAX_CONSECUTIVE_FAILURES) {
        giveUp(LOST_CONTACT_MESSAGE);
        return;
      }
    }
    schedulePoll();
  }

  function track(initial: MailProgress): void {
    stopFollowing();
    progress.value = initial;
    consecutiveFailures = 0;
    schedulePoll();
  }

  async function adopt(): Promise<void> {
    const id = followId;
    try {
      const payload = await getJson<MailProgressResponse>(progressApiUrl);
      if (id === followId && payload.mail_progress != null) {
        track(payload.mail_progress);
      }
    } catch {
      // Nothing to show; the run, if any, carries on server-side regardless.
    }
  }

  function reset(): void {
    stopFollowing();
    progress.value = null;
  }

  onBeforeUnmount(stopFollowing);

  return { progress, percent, finished, failed, track, adopt, reset };
}
