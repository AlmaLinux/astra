import { plural } from "../shared/plural";

// The server reports running or done; stalled is how the client shows a run it lost contact with.
export type MailProgressState = "running" | "done" | "stalled";

export interface MailProgress {
  state: MailProgressState;
  total: number;
  processed: number;
  emailed: number;
  skipped: number;
  failures: number;
  message?: string;
}

/**
 * What went wrong in a finished run, or "" when every recipient was handled. Shown next to the
 * run's summary so a partial run isn't reported as a plain success once the progress dialog closes.
 */
export function mailProgressProblem(progress: MailProgress): string {
  if (progress.state === "stalled") {
    return progress.message ?? "";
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
