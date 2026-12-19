import { flushPromises } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useMailProgress } from "../useMailProgress";
import type { MailProgress } from "../types";

const running: MailProgress = {
  state: "running",
  total: 10,
  processed: 2,
  emailed: 2,
  skipped: 0,
  failures: 0,
  message: "",
};

const ok = (mailProgress: MailProgress | null) => new Response(JSON.stringify({ ok: true, mail_progress: mailProgress }));
const failure = (status: number, error: string) => new Response(JSON.stringify({ ok: false, error }), { status });

// Lets the timers fire and the awaited fetch settle, `ms` of fake time at a time.
async function advance(ms: number): Promise<void> {
  await vi.advanceTimersByTimeAsync(ms);
  await flushPromises();
}

describe("useMailProgress", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    // Pages carry no Vue instance here; the composable's unmount hook is not under test.
    vi.spyOn(console, "warn").mockImplementation(() => undefined);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("stops polling and reports the server's message when access is lost", async () => {
    const fetchMock = vi.fn().mockResolvedValue(failure(403, "You may not view this run."));
    vi.stubGlobal("fetch", fetchMock);
    const { track, progress, finished, failed } = useMailProgress("/api/v1/mail-progress", vi.fn());

    track(running);
    await advance(1000);
    await advance(60_000);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(finished.value).toBe(true);
    expect(failed.value).toBe(true);
    expect(progress.value?.message).toBe("You may not view this run.");
    expect(progress.value?.processed).toBe(2);
  });

  it("stops polling and enables Continue when the runner gave up on the run", async () => {
    const gaveUp: MailProgress = { ...running, state: "failed", failure: "RuntimeError: boom" };
    const fetchMock = vi.fn().mockResolvedValue(ok(gaveUp));
    vi.stubGlobal("fetch", fetchMock);
    const { track, finished, failed } = useMailProgress("/api/v1/mail-progress", vi.fn());

    track(running);
    await advance(1000);
    await advance(60_000);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(finished.value).toBe(true);
    expect(failed.value).toBe(true);
  });

  it("backs off on server errors and gives up after a few minutes of failures", async () => {
    const fetchMock = vi.fn().mockResolvedValue(failure(500, "Boom"));
    vi.stubGlobal("fetch", fetchMock);
    const { track, progress, finished } = useMailProgress("/api/v1/mail-progress", vi.fn());

    track(running);
    await advance(1000);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    // The retry is not 1 s later.
    await advance(1000);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await advance(1000);
    expect(fetchMock).toHaveBeenCalledTimes(2);

    await advance(10 * 60_000);

    const polls = fetchMock.mock.calls.length;
    expect(polls).toBeGreaterThan(5);
    expect(polls).toBeLessThan(15);
    await advance(10 * 60_000);
    expect(fetchMock).toHaveBeenCalledTimes(polls);
    expect(finished.value).toBe(true);
    expect(progress.value?.message).toMatch(/lost contact with the server/i);
  });

  it("keeps polling through one dropped request and resets the backoff", async () => {
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new TypeError("network down"))
      .mockResolvedValueOnce(ok({ ...running, processed: 5 }))
      .mockResolvedValue(ok({ ...running, state: "done", processed: 10 }));
    vi.stubGlobal("fetch", fetchMock);
    const { track, progress, finished } = useMailProgress("/api/v1/mail-progress", vi.fn());

    track(running);
    await advance(1000);
    await advance(2000);
    expect(progress.value?.processed).toBe(5);
    expect(finished.value).toBe(false);
    await advance(1000);

    expect(progress.value?.state).toBe("done");
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("calls onExpired when the progress record is gone", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(ok(null)));
    const onExpired = vi.fn();
    const { track } = useMailProgress("/api/v1/mail-progress", onExpired);

    track(running);
    await advance(1000);

    expect(onExpired).toHaveBeenCalledTimes(1);
  });
});
