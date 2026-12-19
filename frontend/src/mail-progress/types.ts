import { plural } from "../shared/plural";

// The server reports running, done or failed (the runner gave up); stalled is how the client
// shows a run it lost contact with.
export type MailProgressState = "running" | "done" | "failed" | "stalled";

export interface MailProgress {
  state: MailProgressState;
  total: number;
  processed: number;
  emailed: number;
  skipped: number;
  failures: number;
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
  if (progress.failures > 0) {
    return `Failed to queue ${progress.failures} ${plural(progress.failures, "email")}.`;
  }
  return "";
}

export interface MailProgressResponse {
  ok: boolean;
  error?: string;
  mail_progress?: MailProgress | null;
}
