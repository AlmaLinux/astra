import { plural } from "../shared/plural";

// The server reports running, done or failed (the runner gave up); stalled is how the client
// shows a run it lost contact with.
export type MailProgressState = "running" | "done" | "failed" | "stalled";

export interface MailProgress {
  state: MailProgressState;
  total: number;
  processed: number;
  // Handed to the mail queue. Not delivered: the three counts below say what became of those.
  emailed: number;
  skipped: number;
  // Could not be queued at all.
  failures: number;
  delivered: number;
  pending_delivery: number;
  delivery_failed: number;
  // Client-side note for a stalled run.
  message?: string;
  // Why the runner gave up on a failed run.
  failure?: string;
}

/** The warning shown for a run that did not complete, or "" when there is none. */
export function mailProgressWarning(progress: MailProgress): string {
  if (progress.state === "failed") {
    const reason = progress.failure ? ` (${progress.failure})` : "";
    return `Email delivery was stopped after repeated errors${reason}. Some recipients were not emailed; ask a maintainer to requeue this run.`;
  }
  return progress.message ?? "";
}

/**
 * What went wrong in a finished run, or "" when every recipient was handled. Shown next to the
 * run's summary so a partial run isn't reported as a plain success once the progress dialog closes.
 */
export function mailProgressProblem(progress: MailProgress): string {
  if (progress.state === "stalled" || progress.state === "failed") {
    return mailProgressWarning(progress);
  }
  const problems: string[] = [];
  if (progress.failures > 0) {
    problems.push(`Failed to queue ${progress.failures} ${plural(progress.failures, "email")}.`);
  }
  if (progress.delivery_failed > 0) {
    problems.push(`${progress.delivery_failed} queued ${plural(progress.delivery_failed, "email")} could not be delivered and will not be retried.`);
  }
  return problems.join(" ");
}

/**
 * What became of the queued emails, for the line after the "queued" count. Delivery carries on
 * after the run finishes, so a zero is not mentioned and nothing here says "sent" for a queued email.
 */
export function mailDeliverySummary(progress: MailProgress): string {
  const parts: string[] = [];
  if (progress.delivered > 0) {
    parts.push(`${progress.delivered} delivered`);
  }
  if (progress.pending_delivery > 0) {
    parts.push(`${progress.pending_delivery} waiting for delivery`);
  }
  return parts.join(" · ");
}

/** Queued emails the mail queue is still working on; the run is done but its outcome is not final. */
export function mailAwaitingDelivery(progress: MailProgress): boolean {
  return progress.state === "done" && progress.pending_delivery > 0;
}

export interface MailProgressResponse {
  ok: boolean;
  error?: string;
  mail_progress?: MailProgress | null;
}
